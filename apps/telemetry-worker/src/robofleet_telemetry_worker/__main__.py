"""Entry point: `robofleet-telemetry-worker` (or `python -m robofleet_telemetry_worker`).

    uv run --env-file .env robofleet-telemetry-worker

Consumes robot.telemetry.v1, drops the events already done (Redis
`dedupe:v1:{robot_id}:{event_id}`, Phase 2 step H3), writes each batch's history documents to
MongoDB (`telemetry.samples`, step H2), sends invalid and store-rejected records to the DLQ
(`dlq.telemetry-ingest`, step H4), then maintains the Redis live:v1 read model and marks the
events done. After each batch, the liveness monitor (step H5, ADR-0022) moves the robots that went
silent on event time to STALE then OFFLINE. Logs are JSON lines on stderr. Exit codes:
- 0: clean shutdown (SIGTERM/SIGINT, or Ctrl+C/Ctrl+Break on Windows);
- 1: Redis or MongoDB unreachable at startup or for longer than the retry budget, MongoDB refusing
  the writer (credentials, rights), the DLQ topic missing at startup or the DLQ unavailable for
  longer than the retry budget, an unexpected error (logged by its class only), a fatal Kafka
  client error, or a Kafka client that is stuck: a call still waiting after CALL_DEADLINE_S, or a
  client cut off while Kafka answers others. A broker outage with no commit in flight is waited
  out (librdkafka reconnects); one that holds a commit longer than the deadline ends the worker,
  and its supervisor starts it again;
- 2: configuration error (TELEMETRY_MONGO_WRITER_PASSWORD missing included).
Exit code 3 (a poison record halted the worker) is gone since step H4: such a record now goes to
the DLQ and the worker carries on.
"""

import asyncio
import logging
import os
import socket
import sys
import uuid
from typing import NoReturn

from pydantic import ValidationError

from . import __version__
from .config import WorkerSettings, describe_errors
from .consume_loop import TelemetryWorker
from .external_systems import StoreFatalError, StoreUnavailableError, WorkerFatalError
from .health import HealthFile
from .kafka_consumer import (
    CALL_DEADLINE_S,
    KafkaConsumerError,
    KafkaTelemetryConsumer,
    consumer_config,
)
from .logs import configure_logging, get_logger, set_run_id
from .mongo_store import MongoHistoryStore, create_mongo_client
from .record_processor import RecordProcessor
from .redis_store import RedisLiveStateStore, create_redis_client
from .rejected_messages import DeadLetterTopicError, KafkaDeadLetterProducer, producer_config
from .robot_offline_monitor import LivenessMonitor
from .robot_offline_rules import LivenessSettings, LivenessTracker
from .stop_signals import install_stop_handlers
from .worker_options import WorkerOptions

_PROG = "robofleet-telemetry-worker"
EXIT_FAILURE = 1
EXIT_CONFIG = 2
# For the stores together, when the Kafka client is stuck (the DLQ flush alone may take 5 s).
CLOSE_TIMEOUT_S = 10.0
_log = get_logger("main")


async def run(settings: WorkerSettings, mongo_writer_password: str) -> int:
    # Worker-level log lines carry this run id; record-level lines carry the event's own id.
    set_run_id(str(uuid.uuid4()))
    stop = asyncio.Event()
    remove_handlers = install_stop_handlers(asyncio.get_running_loop(), stop)
    client_id = f"telemetry-worker-{socket.gethostname()}-{os.getpid()}"
    store = RedisLiveStateStore(
        create_redis_client(settings.redis_url, settings.redis_password_value()),
        dedupe_ttl_s=settings.telemetry_dedupe_ttl_s,
    )
    history = MongoHistoryStore(
        create_mongo_client(settings.telemetry_mongo_url, mongo_writer_password)
    )
    dead_letters = KafkaDeadLetterProducer(
        producer_config(settings.kafka_bootstrap_servers, f"{client_id}-dlq"),
        topic=settings.telemetry_dlq_topic,
        group_id=settings.telemetry_group_id,
    )
    consumer = KafkaTelemetryConsumer(
        consumer_config(settings.kafka_bootstrap_servers, settings.telemetry_group_id, client_id),
        batch_size=settings.telemetry_batch_max_records,
        poll_timeout_s=settings.telemetry_batch_max_wait_ms / 1000,
        call_deadline_s=CALL_DEADLINE_S,
    )
    _log.info(
        "worker starting",
        extra={
            "fields": {
                "version": __version__,
                "bootstrap_servers": settings.kafka_bootstrap_servers,
                "group_id": settings.telemetry_group_id,
                "redis_url": settings.redis_url,  # never carries credentials (validated)
                # The hosts only: the URL's options are not logged (validated: no credentials).
                "mongo_hosts": settings.mongo_hosts(),
                "batch_max_records": settings.telemetry_batch_max_records,
                "batch_max_wait_ms": settings.telemetry_batch_max_wait_ms,
                "max_record_bytes": settings.telemetry_max_record_bytes,
                "dedupe_ttl_s": settings.telemetry_dedupe_ttl_s,
                "dlq_topic": settings.telemetry_dlq_topic,
                "liveness_stale_after_s": settings.liveness_stale_after_s,
                "liveness_offline_after_s": settings.liveness_offline_after_s,
                "liveness_fallback_after_s": settings.liveness_fallback_after_s,
                "health_file": str(settings.worker_health_file),
            }
        },
    )
    if "localhost" in settings.kafka_bootstrap_servers:
        _log.warning("KAFKA_BOOTSTRAP_SERVERS uses localhost; prefer 127.0.0.1 (ADR-0013)")
    liveness = LivenessMonitor(
        LivenessTracker(
            LivenessSettings(
                stale_after_s=settings.liveness_stale_after_s,
                offline_after_s=settings.liveness_offline_after_s,
                fallback_after_s=settings.liveness_fallback_after_s,
            )
        ),
        store,
    )
    worker = TelemetryWorker(
        consumer,
        RecordProcessor(store, max_record_bytes=settings.telemetry_max_record_bytes),
        history=history,
        dead_letters=dead_letters,
        stop=stop,
        options=WorkerOptions(
            commit_every_records=settings.telemetry_commit_every_records,
            commit_interval_s=settings.telemetry_commit_interval_ms / 1000,
        ),
        health=HealthFile(settings.worker_health_file),
        liveness=liveness,
    )
    try:
        await store.check()
        await history.check()
        await dead_letters.ensure_topic()
        dead_letters.start()  # the periodic poll(0) between dead letters
        await worker.run()
    except (
        StoreUnavailableError,
        StoreFatalError,
        WorkerFatalError,
        KafkaConsumerError,
        DeadLetterTopicError,
    ) as error:
        _log.error("worker failed", extra={"fields": {"error": str(error)}})
        return EXIT_FAILURE
    finally:
        await consumer.close()
        if consumer.broken:
            closes = [asyncio.create_task(it.close()) for it in (dead_letters, store, history)]
            await asyncio.wait(closes, timeout=CLOSE_TIMEOUT_S)
            _exit_now()
        await dead_letters.close()  # flush (nothing is normally queued: each send waits)
        await store.close()
        await history.close()
        remove_handlers()
    return 0


def _exit_now() -> NoReturn:
    """Leave without waiting for the Kafka client's threads. A normal exit joins them, and one of
    them is inside a library call that never returns; so would the end of asyncio.run(), which is
    why this is called before it."""
    _log.error("leaving without the stuck kafka client", extra={"fields": {"exit": EXIT_FAILURE}})
    logging.shutdown()
    os._exit(EXIT_FAILURE)


def main() -> int:
    configure_logging()
    try:
        settings = WorkerSettings()
    except ValidationError as error:
        for line in describe_errors(error):
            print(f"{_PROG}: error: {line}", file=sys.stderr)
        return EXIT_CONFIG
    mongo_writer_password = settings.mongo_writer_password_value()
    if mongo_writer_password is None:
        print(f"{_PROG}: error: TELEMETRY_MONGO_WRITER_PASSWORD is not set", file=sys.stderr)
        return EXIT_CONFIG
    try:
        return asyncio.run(run(settings, mongo_writer_password))
    except Exception as error:
        # An unexpected error (a bug, an unclassified library error): the error class only. Its
        # text, or a traceback, could quote a server reply or a payload.
        _log.error(
            "worker failed: unexpected error",
            extra={"fields": {"error_type": type(error).__name__}},
        )
        return EXIT_FAILURE


if __name__ == "__main__":
    raise SystemExit(main())

"""Entry point: `robofleet-telemetry-worker` (or `python -m robofleet_telemetry_worker`).

    uv run --env-file .env robofleet-telemetry-worker

Consumes robot.telemetry.v1 and maintains the Redis live:v1 read model. Logs are JSON lines on
stderr. Exit codes:
- 0: clean shutdown (SIGTERM/SIGINT, or Ctrl+C/Ctrl+Break on Windows);
- 1: Redis unreachable at startup or for longer than the retry budget, or a fatal Kafka client
  error (a broker outage is not one: librdkafka keeps reconnecting and the worker keeps waiting);
- 2: configuration error;
- 3: poison record (a non-retryable error on one record; Phase 2 sends it to the DLQ instead).
"""

import asyncio
import os
import socket
import sys
import uuid

from pydantic import ValidationError

from . import __version__
from .application import (
    PoisonRecordError,
    RecordProcessor,
    StoreUnavailableError,
    TelemetryWorker,
    WorkerFatalError,
    WorkerOptions,
)
from .config import WorkerSettings, describe_errors
from .health import HealthFile
from .kafka_consumer import KafkaConsumerError, KafkaTelemetryConsumer, consumer_config
from .logs import configure_logging, get_logger, set_run_id
from .redis_store import RedisLiveStateStore, create_redis_client
from .shutdown import install_stop_handlers

_PROG = "robofleet-telemetry-worker"
EXIT_FAILURE = 1
EXIT_CONFIG = 2
EXIT_POISON_RECORD = 3
_log = get_logger("main")


async def run(settings: WorkerSettings) -> int:
    # Worker-level log lines carry this run id; record-level lines carry the event's own id.
    set_run_id(str(uuid.uuid4()))
    stop = asyncio.Event()
    remove_handlers = install_stop_handlers(asyncio.get_running_loop(), stop)
    client_id = f"telemetry-worker-{socket.gethostname()}-{os.getpid()}"
    store = RedisLiveStateStore(
        create_redis_client(settings.redis_url, settings.redis_password_value())
    )
    consumer = KafkaTelemetryConsumer(
        consumer_config(settings.kafka_bootstrap_servers, settings.telemetry_group_id, client_id)
    )
    _log.info(
        "worker starting",
        extra={
            "fields": {
                "version": __version__,
                "bootstrap_servers": settings.kafka_bootstrap_servers,
                "group_id": settings.telemetry_group_id,
                "redis_url": settings.redis_url,  # never carries credentials (validated)
                "health_file": str(settings.worker_health_file),
            }
        },
    )
    if "localhost" in settings.kafka_bootstrap_servers:
        _log.warning("KAFKA_BOOTSTRAP_SERVERS uses localhost; prefer 127.0.0.1 (ADR-0013)")
    worker = TelemetryWorker(
        consumer,
        RecordProcessor(store),
        stop=stop,
        options=WorkerOptions(
            commit_every_records=settings.telemetry_commit_every_records,
            commit_interval_s=settings.telemetry_commit_interval_ms / 1000,
        ),
        health=HealthFile(settings.worker_health_file),
    )
    try:
        await store.check()
        await worker.run()
    except PoisonRecordError as error:
        _log.error("worker halted on a poison record", extra={"fields": {"error": str(error)}})
        return EXIT_POISON_RECORD
    except (StoreUnavailableError, WorkerFatalError, KafkaConsumerError) as error:
        _log.error("worker failed", extra={"fields": {"error": str(error)}})
        return EXIT_FAILURE
    finally:
        await consumer.close()
        await store.close()
        remove_handlers()
    return 0


def main() -> int:
    configure_logging()
    try:
        settings = WorkerSettings()
    except ValidationError as error:
        for line in describe_errors(error):
            print(f"{_PROG}: error: {line}", file=sys.stderr)
        return EXIT_CONFIG
    return asyncio.run(run(settings))


if __name__ == "__main__":
    raise SystemExit(main())

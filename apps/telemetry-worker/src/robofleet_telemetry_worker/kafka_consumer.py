"""Kafka adapter of ConsumerPort: `confluent_kafka.aio.AIOConsumer` (ADR-0013, spike finding 2).

- Group `telemetry-ingest` (TELEMETRY_GROUP_ID), topic `robot.telemetry.v1`.
- `enable.auto.commit=false`: offsets are committed explicitly, synchronously, and only for
  records whose Redis write succeeded (consume_loop.TelemetryWorker). `auto.offset.reset=earliest`:
  a new group starts from the oldest retained record (the live state is rebuildable from Kafka).
- `consume(num_messages, timeout)` amortizes AIOConsumer's thread-pool hop over a batch. The short
  timeout keeps a stop request noticed within about `poll_timeout_s`. A call in flight is never
  cancelled: its executor thread would keep running and `close()` would queue behind it.
- Every library call has a deadline (`CALL_DEADLINE_S`). librdkafka 2.16.0 can stay cut off from
  Kafka for good after a stall, and a synchronous commit then never returns (README, "When the
  Kafka client is stuck"). Past the deadline the consumer is `broken`: `KafkaConsumerError`, and no
  library call any more, not even `close()`, which would wait behind the stuck one. The process
  must then exit (`__main__`); a new consumer here would leave the old one in the group.
- The same fault with no commit in flight only looks like a quiet topic. After
  `IDLE_PROBE_AFTER_S` without a record, `poll_batch` asks Kafka for the topic, with this client
  and, if that fails, with a fresh one: see `_check_connection`.
- AIOConsumer runs callbacks on the event loop and awaits them, so `on_revoke`, `on_lost`,
  `on_assign` and `error_cb` must be coroutines. A commit made from `on_revoke` is a re-entrant
  call that AIOConsumer admits (see `_common.ReentryContext`).
- Bootstrap with 127.0.0.1, never localhost (ADR-0013).
- Lag (`caught_up`, the liveness monitor's gate, Phase 2 step H5): AIOConsumer 2.16.2 exposes
  `position()` and `get_watermark_offsets()`, each run in its executor (never blocking the loop).
  Lag per owned partition = cached high watermark - position. The CACHED watermarks come from the
  fetch responses, empty ones included (measured on apache/kafka:4.4.0), so no broker round trip
  per poll; they read -1001 until the first fetch (not caught up). librdkafka reports position
  -1001 until a record of the partition is consumed (also after a seek, and after a restart with
  nothing new to read), so such a partition is compared from where its fetch started: the committed
  offset (one OffsetFetch per partition and assignment, cached until a rewind or a rebalance), or
  with no commit, the cached low watermark (auto.offset.reset=earliest). Any error reads as "not
  caught up". The poll-count fallback of the plan is not needed.
"""

import asyncio
import logging
import time
from collections.abc import Callable, Coroutine
from typing import Any

from confluent_kafka import OFFSET_INVALID, KafkaError, KafkaException, TopicPartition
from confluent_kafka.admin import AdminClient
from confluent_kafka.aio import AIOConsumer

from .config import TELEMETRY_TOPIC
from .external_systems import (
    AssignHandler,
    CommitError,
    ConsumedRecord,
    Header,
    PartitionKey,
    RevokeHandler,
)
from .logs import get_logger

__all__ = [
    "CALL_DEADLINE_S",
    "TELEMETRY_TOPIC",
    "KafkaConsumerError",
    "KafkaTelemetryConsumer",
    "consumer_config",
    "kafka_answers",
]

# The longest one library call may take. After a stall, a commit that did recover took 30 s
# (measured), and the group drops a silent member after 45 s (session.timeout.ms), so a call still
# waiting at 60 s has nothing left to win. Part of the budget of worker_options.WorkerOptions.
CALL_DEADLINE_S = 60.0
# This long without a record, ask Kafka whether this client is still connected.
IDLE_PROBE_AFTER_S = 60.0
PROBE_TIMEOUT_S = 5.0
# Between two probes while they fail, so a refused connection is not retried on every poll.
PROBE_RETRY_S = 5.0

_log = get_logger("kafka")


class KafkaConsumerError(Exception):
    """The consumer cannot go on: librdkafka reports a fatal error, a library call did not return
    within its deadline, or this client is cut off while Kafka answers another one."""


def consumer_config(bootstrap_servers: str, group_id: str, client_id: str) -> dict[str, Any]:
    return {
        "bootstrap.servers": bootstrap_servers,
        "group.id": group_id,
        "client.id": client_id,
        "enable.auto.commit": False,
        "auto.offset.reset": "earliest",
        # Explicit, so the store-retry budget (worker_options.WorkerOptions) can be checked against
        # it: the worker must call consume() again within this interval or it leaves the group.
        "max.poll.interval.ms": 300_000,
        # Bound the memory of the pre-fetch queue (librdkafka defaults: 64 MiB queued, 50 MiB per
        # fetch response), so a burst of large records cannot fill the pod's memory limit before
        # the worker's own size cap (TELEMETRY_MAX_RECORD_BYTES) sees them. 16 MiB still holds
        # tens of thousands of telemetry records, far more than one poll batch.
        "queued.max.messages.kbytes": 16_384,
        "fetch.max.bytes": 16 * 1024 * 1024,
        # librdkafka's own logs go through the JSON logger (AIOConsumer forwards them to the loop).
        "logger": logging.getLogger("robofleet_telemetry_worker.librdkafka"),
    }


def kafka_answers(config: dict[str, Any], topic: str) -> bool:
    """Whether a fresh client gets an answer from Kafka. Blocking: call it in a thread."""
    client = AdminClient(
        {
            "bootstrap.servers": config["bootstrap.servers"],
            "client.id": f"{config['client.id']}-probe",
            "log_level": 0,  # its failure is an answer here, not something to log
        }
    )
    try:
        client.list_topics(topic, timeout=PROBE_TIMEOUT_S)
    except KafkaException:
        return False
    return True


AIOConsumerFactory = Callable[[dict[str, Any]], Any]
KafkaAnswers = Callable[[dict[str, Any], str], bool]


def _header_name(name: Any) -> str:
    if not isinstance(name, str):
        raise TypeError("header name is not a str")
    return name


def _header_value(value: Any) -> bytes | None:
    if value is None or isinstance(value, bytes):
        return value
    if isinstance(value, str):
        return value.encode("utf-8")
    raise TypeError("header value is not bytes")


def _headers(message: Any) -> tuple[tuple[Header, ...], bool]:
    """The record's headers, and whether they had to be dropped. librdkafka returns None or a list
    of (str, bytes | None); a str value (never sent by librdkafka, but allowed by the client's
    type) is encoded. Headers come from any producer: one the client cannot convert (a name that
    is not UTF-8, a malformed item) must not crash poll_batch, or the record would halt the worker
    on every restart (security review N1 of H4). They are dropped instead (True), and the record
    still goes through validation, then the DLQ if it is invalid."""
    try:
        raw = message.headers()
        if not raw:
            return (), False
        items = raw.items() if isinstance(raw, dict) else raw
        headers = tuple((_header_name(name), _header_value(value)) for name, value in items)
    except (UnicodeError, TypeError, ValueError) as error:
        _log.warning(
            "unreadable record headers dropped",
            extra={
                "fields": {
                    "error_type": type(error).__name__,
                    "partition": message.partition(),
                    "offset": message.offset(),
                }
            },
        )
        return (), True
    return headers, False


def _keys(partitions: list[TopicPartition]) -> list[PartitionKey]:
    return [(tp.topic, tp.partition) for tp in partitions]


class KafkaTelemetryConsumer:
    def __init__(
        self,
        config: dict[str, Any],
        *,
        topic: str = TELEMETRY_TOPIC,
        batch_size: int = 100,
        poll_timeout_s: float = 0.5,
        lag_query_timeout_s: float = 5.0,
        factory: AIOConsumerFactory = AIOConsumer,
        call_deadline_s: float = CALL_DEADLINE_S,
        idle_probe_after_s: float = IDLE_PROBE_AFTER_S,
        kafka_answers: KafkaAnswers = kafka_answers,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = {**config, "error_cb": self._on_error}
        self._topic = topic
        self._batch_size = batch_size
        self._poll_timeout_s = poll_timeout_s
        self._lag_query_timeout_s = lag_query_timeout_s
        self._factory = factory
        self._consumer: Any = None
        self._closing = False
        self._on_assign: AssignHandler | None = None
        self._on_revoke: RevokeHandler | None = None
        self._fatal: KafkaError | None = None
        self._call_deadline_s = call_deadline_s
        # True once the client is given up: the process must exit without waiting for its threads.
        self.broken = False
        self._idle_probe_after_s = idle_probe_after_s
        self._kafka_answers = kafka_answers
        self._monotonic = monotonic
        self._next_probe_at = 0.0
        self._last_probe_failed = False
        # Since when our probes fail although Kafka answers another client.
        self._cut_off_since: float | None = None
        # H5: the partitions this member owns, and where the fetch of a partition with nothing
        # consumed yet started (committed offset, or the low watermark): see `caught_up`.
        self._owned_partitions: set[PartitionKey] = set()
        self._starts: dict[PartitionKey, int] = {}

    async def start(self, on_assign: AssignHandler, on_revoke: RevokeHandler) -> None:
        # AIOConsumer needs the running loop, so it is created here and not in __init__.
        self._on_assign = on_assign
        self._on_revoke = on_revoke
        self._consumer = self._factory(self._config)
        self._note_connected()
        await self._call(
            "subscribe",
            [self._topic],
            on_assign=self._assigned,
            on_revoke=self._revoked,
            on_lost=self._lost,
        )
        _log.info("kafka consumer subscribed", extra={"fields": {"topic": self._topic}})

    async def poll_batch(self) -> list[ConsumedRecord]:
        self._raise_if_fatal()
        messages = await self._call(
            "consume", num_messages=self._batch_size, timeout=self._poll_timeout_s
        )
        records: list[ConsumedRecord] = []
        for message in messages:
            error: KafkaError | None = message.error()
            if error is not None:
                if error.fatal():
                    raise KafkaConsumerError(f"fatal consumer error: {error.str()}")
                _log.warning(
                    "kafka consumer error",
                    extra={"fields": {"error": error.str(), "error_code": error.name()}},
                )
                continue
            headers, headers_dropped = _headers(message)
            records.append(
                ConsumedRecord(
                    topic=message.topic(),
                    partition=message.partition(),
                    offset=message.offset(),
                    value=message.value(),
                    # Kept for the DLQ record (Phase 2 step H4): key and headers go unchanged.
                    key=message.key(),
                    headers=headers,
                    headers_dropped=headers_dropped,
                )
            )
        self._raise_if_fatal()
        if records:
            self._note_connected()
        elif self._monotonic() >= self._next_probe_at:
            await self._check_connection()
        return records

    async def commit(self, offsets: dict[PartitionKey, int]) -> None:
        """Raises CommitError, or KafkaConsumerError when the commit does not return in time (the
        worker must then stop, not carry on without it)."""
        if self.broken:
            raise CommitError("no commit: the kafka client is stuck")
        partitions = [
            TopicPartition(topic, partition, offset)
            for (topic, partition), offset in offsets.items()
        ]
        try:
            result: list[TopicPartition] = await self._call(
                "commit", offsets=partitions, asynchronous=False
            )
        except KafkaException as error:
            raise CommitError(f"commit failed: {error}") from error
        failed = [f"{tp.topic}[{tp.partition}]: {tp.error}" for tp in result or [] if tp.error]
        if failed:
            raise CommitError(f"commit failed for {', '.join(failed)}")
        _log.debug(
            "offsets committed",
            extra={"fields": {"offsets": {f"{t}[{p}]": o for (t, p), o in offsets.items()}}},
        )

    async def rewind(self, positions: dict[PartitionKey, int]) -> None:
        """Seek owned partitions back to records fetched but not handled (batch deadline). The next
        consume() starts there, so nothing is skipped."""
        for (topic, partition), offset in positions.items():
            await self._call("seek", TopicPartition(topic, partition, offset))
            self._starts.pop((topic, partition), None)  # position reads -1001 again after a seek
        _log.info(
            "partitions rewound",
            extra={"fields": {"positions": {f"{t}[{p}]": o for (t, p), o in positions.items()}}},
        )

    async def caught_up(self) -> bool:
        """True when every owned partition has been read up to its high watermark as known from
        the last fetch response (lag 0). False with no partition, before the first fetch, while a
        partition lags, when a query fails, or while the idle probe fails (the cached watermarks
        are then too old to prove anything). Local calls only, except ONE OffsetFetch (bounded by
        `lag_query_timeout_s`) for the partitions nothing was consumed from since their
        assignment, whose starts are then cached."""
        if self._consumer is None or not self._owned_partitions or self._last_probe_failed:
            return False
        owned = sorted(self._owned_partitions)
        try:
            positions: list[TopicPartition] = await self._call(
                "position", [TopicPartition(topic, partition) for topic, partition in owned]
            )
            unread: dict[PartitionKey, tuple[int, int]] = {}  # key -> (low, high)
            for tp in positions:
                if tp.error is not None:
                    return False
                marks = await self._call(
                    "get_watermark_offsets", TopicPartition(tp.topic, tp.partition), cached=True
                )
                if marks is None:
                    return False
                low, high = marks
                if high < 0 or low < 0:
                    return False  # no fetch response yet
                if tp.offset >= 0:
                    if high > tp.offset:
                        return False
                else:
                    unread[(tp.topic, tp.partition)] = (low, high)
            if not await self._load_starts({key: low for key, (low, _high) in unread.items()}):
                return False
            return all(high <= self._starts[key] for key, (_low, high) in unread.items())
        except (KafkaException, RuntimeError) as error:
            # RuntimeError: the consumer closed meanwhile. Both mean "not known to be caught up".
            _log.debug("lag check failed", extra={"fields": {"error_type": type(error).__name__}})
            return False

    async def _load_starts(self, lows: dict[PartitionKey, int]) -> bool:
        """Cache where the fetch of each partition with nothing consumed yet started: its
        committed offset, or (never committed, auto.offset.reset=earliest) its low watermark. One
        OffsetFetch for all the partitions not cached yet. False when it failed (nothing cached
        from it)."""
        missing = sorted(key for key in lows if key not in self._starts)
        if not missing:
            return True
        committed: list[TopicPartition] = await self._call(
            "committed",
            [TopicPartition(*key) for key in missing],
            timeout=self._lag_query_timeout_s,
        )
        found = {(tp.topic, tp.partition): tp for tp in committed or []}
        if any(key not in found or found[key].error is not None for key in missing):
            return False
        for key in missing:
            offset = found[key].offset
            self._starts[key] = offset if offset != OFFSET_INVALID and offset >= 0 else lows[key]
        return True

    async def close(self) -> None:
        """Leave the group and free the pool. Idempotent. The reference is kept until close()
        returns: closing fires a final revoke, whose hook may commit what is still pending (after a
        failed shutdown commit). AIOConsumer admits that re-entrant commit while it closes.
        Never raises for a stuck client: `_call` leaves it alone, and `broken` tells the caller."""
        if self._consumer is None or self._closing:
            return
        self._closing = True
        try:
            await self._call("close")
        except KafkaConsumerError:
            return  # _give_up logged it
        finally:
            self._consumer = None
        _log.info("kafka consumer closed")

    # --- a client that is stuck ------------------------------------------------------------------

    async def _call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """One library call, with the deadline."""
        if self.broken:
            raise KafkaConsumerError(f"no {method}(): the kafka client is stuck")
        return await self._within_deadline(method, getattr(self._consumer, method)(*args, **kwargs))

    async def _within_deadline(self, name: str, call: Coroutine[Any, Any, Any]) -> Any:
        task = asyncio.create_task(call)
        # Not wait_for(): it cancels the call, then waits for it to end. AIOConsumer.close() ends
        # only when its executor's threads do, the stuck one included.
        done, _late = await asyncio.wait({task}, timeout=self._call_deadline_s)
        if not done:
            raise self._give_up(f"{name}() did not return within {self._call_deadline_s:g} s")
        return task.result()

    def _give_up(self, reason: str) -> KafkaConsumerError:
        self.broken = True
        _log.error("kafka client is stuck, giving it up", extra={"fields": {"reason": reason}})
        return KafkaConsumerError(f"the kafka client is stuck: {reason}")

    def _note_connected(self) -> None:
        self._next_probe_at = self._monotonic() + self._idle_probe_after_s
        self._last_probe_failed = False
        self._cut_off_since = None

    async def _check_connection(self) -> None:
        """No record for a long time: a quiet topic, a Kafka outage, or a client that will never
        reconnect? Owning no partition says nothing: a standby replica is in that state."""
        try:
            await self._call("list_topics", self._topic, timeout=PROBE_TIMEOUT_S)
        except KafkaException as error:
            _log.warning(
                "no record for a while and kafka does not answer",
                extra={"fields": {"error": str(error)}},
            )
        else:
            self._note_connected()
            return
        self._last_probe_failed = True
        other_client_works = await self._within_deadline(
            "probe client", asyncio.to_thread(self._kafka_answers, self._config, self._topic)
        )
        now = self._monotonic()
        self._next_probe_at = now + PROBE_RETRY_S
        if not other_client_works:
            self._cut_off_since = None  # a real outage: librdkafka reconnects when it ends
        elif self._cut_off_since is None:
            self._cut_off_since = now  # Kafka may just be back: leave this client time to reconnect
            _log.warning(
                "kafka answers another client: this one is given up unless it reconnects",
                extra={"fields": {"within_s": self._call_deadline_s}},
            )
        elif now - self._cut_off_since >= self._call_deadline_s:
            raise self._give_up(
                f"Kafka answers another client, but not this one for {self._call_deadline_s:g} s"
            )

    # --- callbacks (coroutines, run on the event loop by AIOConsumer) ----------------------------

    async def _assigned(self, _consumer: Any, partitions: list[TopicPartition]) -> None:
        self._forget(_keys(partitions))
        self._owned_partitions.update(_keys(partitions))
        if self._on_assign is not None:
            await self._on_assign(_keys(partitions))
        _log.info(
            "partitions assigned",
            extra={"fields": {"partitions": [f"{t}[{p}]" for t, p in _keys(partitions)]}},
        )

    async def _revoked(self, _consumer: Any, partitions: list[TopicPartition]) -> None:
        # The hook commits. If that commit is stuck, so is the consume() that waits for this
        # callback; its deadline started first, so run() gets the error from there and does not
        # depend on what the library does with an exception raised here.
        self._forget(_keys(partitions))
        if self._on_revoke is not None:
            await self._on_revoke(_keys(partitions), False)

    async def _lost(self, _consumer: Any, partitions: list[TopicPartition]) -> None:
        self._forget(_keys(partitions))
        if self._on_revoke is not None:
            await self._on_revoke(_keys(partitions), True)

    def _forget(self, keys: list[PartitionKey]) -> None:
        self._owned_partitions.difference_update(keys)
        for key in keys:
            self._starts.pop(key, None)

    async def _on_error(self, error: KafkaError) -> None:
        # Mostly transient (broker down, all brokers down): librdkafka reconnects by itself.
        if error.fatal():
            self._fatal = error
        _log.warning(
            "kafka client error",
            extra={
                "fields": {"error": error.str(), "error_code": error.name(), "fatal": error.fatal()}
            },
        )

    def _raise_if_fatal(self) -> None:
        if self._fatal is not None:
            raise KafkaConsumerError(f"fatal consumer error: {self._fatal.str()}")

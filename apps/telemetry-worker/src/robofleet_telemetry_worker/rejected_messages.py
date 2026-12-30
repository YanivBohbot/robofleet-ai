"""Kafka adapter of DeadLetterPort: the telemetry DLQ `dlq.telemetry-ingest` (Phase 2 step H4).

- The classic `confluent_kafka.Producer`, not `AIOProducer` (ADR-0013, spike finding 1, the same
  choice as the simulator's KafkaSink). `produce()` only enqueues into librdkafka, so it is called
  on the event loop. Callbacks are served by `poll(0)` (never a blocking poll on the loop): every
  `poll_interval_s` (5 ms) while a send waits for its delivery reports, and every
  `idle_poll_interval_s` (0.5 s) by a background task between sends, so `error_cb` (a fatal
  error included) and librdkafka's logs are served while no record is dead-lettered. `close()`
  cancels that task, then runs the blocking `flush()` in a worker thread, so callbacks never run
  on two threads at once.
- `acks=all` + idempotence: no duplicate or reordering from the producer's own retries. The worker
  waits for the delivery report of each letter before the record's offset becomes pending (the
  commit invariant). A letter not confirmed is retried by the worker: if the first copy was in fact
  written, the DLQ holds it twice (at-least-once; a replay dedupes on event_id).
- `message.timeout.ms` = 5 s (librdkafka's default is 300 s, the whole `max.poll.interval.ms`), so
  one attempt is bounded like a Redis or MongoDB call, and the worker's retry budget holds. The send
  also stops waiting `wait_margin_s` after that timeout, in case a report never comes.
- `message.max.bytes` above the broker's default 1 MiB record batch, so an original record of that
  size plus the DLQ headers is never refused by the client. The DLQ topic's own
  `max.message.bytes` is raised to match (compose `kafka-init`, Helm `kafkaTopics`).
- A letter that cannot fit anyway goes as a STUB (security review S2 of H4): a compressed input
  record can decompress to far more than the DLQ accepts (the consumer's limit is on fetched,
  compressed bytes), and so can its key or headers. Sent as is, it would be refused on every retry
  and halt the worker on every restart. So when the letter's size (key + value + headers) is over
  STUB_THRESHOLD_BYTES, or when the client or the broker refuses it with MSG_SIZE_TOO_LARGE, it is
  sent again at once as a stub: no value, no original headers, the key only up to
  MAX_STUB_KEY_BYTES, plus `original.truncated=true`, `original.value.bytes` (and
  `original.key.bytes` when the key is dropped), and a note at the end of `error.message`. The
  original bytes are lost (they stay in the input topic until its retention ends); the DLQ still
  says which record failed and why.
- `compression.type=zstd`: a letter is a copy of a JSON record, which compresses well, so the DLQ
  topic stays small.
- A fatal producer error (`error_cb`, e.g. the idempotent producer fenced) is not retryable: the
  next send raises WorkerFatalError (exit 1).

The DLQ record (docs/contracts/asyncapi.yaml, `DeadLetter`; event-architecture.md §5):
- the original key and the original value, byte for byte, so a replay (step H8) keeps its
  `event_id`. The value is NOT schema-validated, on purpose: it is the bad record;
- the original headers, except any whose name is a header this adapter writes (RESERVED_HEADERS:
  an untrusted producer must not plant its own `error.class`; a record dead-lettered again keeps
  one value per header). Headers the consumer could not read are flagged with
  `original.headers.dropped=true` (security review N1);
- `error.class` (`DeadLetterClass`), `error.message` (the worker's own reason, printable ASCII,
  capped at MAX_ERROR_MESSAGE_CHARS, never the payload or a server reply), `original.topic`,
  `original.partition`, `original.offset` (decimal), `failed_at` (UTC, ISO 8601 with
  milliseconds), `consumer.group`.
- Bootstrap with 127.0.0.1, never localhost (ADR-0013).
"""

import asyncio
import contextlib
import functools
import logging
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from enum import Enum
from typing import Any, Protocol

from confluent_kafka import KafkaError, KafkaException, Producer

from .external_systems import DeadLetter, Header, WorkerFatalError
from .logs import get_logger

DEFAULT_DLQ_TOPIC = "dlq.telemetry-ingest"
DLQ_HEADERS = (
    "error.class",
    "error.message",
    "original.topic",
    "original.partition",
    "original.offset",
    "failed_at",
    "consumer.group",
)
# Set only on a stub letter (too large for the DLQ) or when the original headers were unreadable.
TRUNCATED_HEADER = "original.truncated"
VALUE_BYTES_HEADER = "original.value.bytes"
KEY_BYTES_HEADER = "original.key.bytes"
HEADERS_DROPPED_HEADER = "original.headers.dropped"
RESERVED_HEADERS = frozenset(
    (*DLQ_HEADERS, TRUNCATED_HEADER, VALUE_BYTES_HEADER, KEY_BYTES_HEADER, HEADERS_DROPPED_HEADER)
)
MAX_ERROR_MESSAGE_CHARS = 512
STUB_NOTE = " [original too large for the DLQ: stub]"
# The broker's default record batch limit (1 MiB + 12 bytes) plus room for the key and headers.
MESSAGE_MAX_BYTES = 1_100_000
# Above this estimated size (key + value + headers), a letter goes as a stub: 16 KiB of room for
# the record and batch overhead that the estimate leaves out.
STUB_THRESHOLD_BYTES = MESSAGE_MAX_BYTES - 16 * 1024
MAX_STUB_KEY_BYTES = 1024
# librdkafka uses the broker code (10) for both its own produce() check and a broker refusal.
_TOO_LARGE = frozenset({KafkaError.MSG_SIZE_TOO_LARGE})
DEFAULT_DELIVERY_TIMEOUT_MS = 5_000
_BUFFER_RETRIES = 100

# The stub types Message as generic; the runtime class is not subscriptable, hence Any.
DeliveryCallback = Callable[[KafkaError | None, Any], None]
# What `Producer.produce` accepts (its stub: a list of (str, str | bytes | None)).
WireHeaders = list[tuple[str, str | bytes | None]]

_log = get_logger("dlq")


class _Produced(Enum):
    QUEUED = "queued"
    TOO_LARGE = "too_large"
    FAILED = "failed"


class DeadLetterTopicError(Exception):
    """The DLQ topic is missing or unreadable at startup (topic auto-creation is off)."""


class ProducerPort(Protocol):
    """The part of `confluent_kafka.Producer` the adapter uses (injectable for unit tests)."""

    def produce(
        self,
        topic: str,
        value: bytes | None = None,
        key: bytes | None = None,
        *,
        on_delivery: DeliveryCallback | None = None,
        headers: WireHeaders | None = None,
    ) -> None: ...

    def poll(self, timeout: float = -1) -> int: ...

    def flush(self, timeout: float = -1) -> int: ...

    def list_topics(self, topic: str | None = None, timeout: float = -1) -> Any: ...


ProducerFactory = Callable[[dict[str, Any]], ProducerPort]
Clock = Callable[[], datetime]


def producer_config(
    bootstrap_servers: str,
    client_id: str,
    *,
    delivery_timeout_ms: int = DEFAULT_DELIVERY_TIMEOUT_MS,
) -> dict[str, Any]:
    return {
        "bootstrap.servers": bootstrap_servers,
        "client.id": client_id,
        "acks": "all",
        "enable.idempotence": True,
        "message.timeout.ms": delivery_timeout_ms,
        "message.max.bytes": MESSAGE_MAX_BYTES,
        "compression.type": "zstd",
        # A dead letter is rare and the worker waits for it: no batching window.
        "linger.ms": 0,
        # librdkafka's own logs go through the JSON logger (served by poll()).
        "logger": logging.getLogger("robofleet_telemetry_worker.librdkafka"),
    }


def _safe_message(text: str, limit: int = MAX_ERROR_MESSAGE_CHARS) -> str:
    """Printable ASCII only (anything else becomes `?`), capped."""
    cleaned = "".join(c if " " <= c <= "~" else "?" for c in text)
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 3] + "..."


def _timestamp(moment: datetime) -> str:
    utc = moment.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


def dead_letter_headers(
    letter: DeadLetter, *, group_id: str, failed_at: datetime, stub: bool = False
) -> list[Header]:
    """The headers of a DLQ record: the original ones (minus RESERVED_HEADERS; none for a stub),
    then the DLQ header contract, each value UTF-8 (ASCII) bytes, then the stub and dropped-headers
    markers when they apply."""
    record = letter.record
    headers: list[Header] = (
        []
        if stub
        else [(name, value) for name, value in record.headers if name not in RESERVED_HEADERS]
    )
    message = (
        _safe_message(letter.error_message, MAX_ERROR_MESSAGE_CHARS - len(STUB_NOTE)) + STUB_NOTE
        if stub
        else _safe_message(letter.error_message)
    )
    values = (
        letter.error_class.value,
        message,
        record.topic,
        str(record.partition),
        str(record.offset),
        _timestamp(failed_at),
        group_id,
    )
    headers.extend(
        (name, value.encode("utf-8")) for name, value in zip(DLQ_HEADERS, values, strict=True)
    )
    if record.headers_dropped:
        headers.append((HEADERS_DROPPED_HEADER, b"true"))
    if stub:
        headers.append((TRUNCATED_HEADER, b"true"))
        headers.append((VALUE_BYTES_HEADER, str(len(record.value or b"")).encode()))
        if _stub_key(record.key) is None and record.key is not None:
            headers.append((KEY_BYTES_HEADER, str(len(record.key)).encode()))
    return headers


def _stub_key(key: bytes | None) -> bytes | None:
    return key if key is not None and len(key) <= MAX_STUB_KEY_BYTES else None


def _wire_size(key: bytes | None, value: bytes | None, headers: Sequence[Header]) -> int:
    """The letter's size before compression, record overhead left out (see STUB_THRESHOLD_BYTES)."""
    return (
        len(key or b"")
        + len(value or b"")
        + sum(len(name.encode("utf-8")) + len(data or b"") for name, data in headers)
    )


def dead_letter_record(
    letter: DeadLetter, *, group_id: str, failed_at: datetime, force_stub: bool = False
) -> tuple[bytes | None, bytes | None, list[Header], bool]:
    """(key, value, headers, is_stub) of the DLQ record: the full letter if it fits under
    STUB_THRESHOLD_BYTES, else (or when `force_stub`) the stub."""
    record = letter.record
    if not force_stub:
        headers = dead_letter_headers(letter, group_id=group_id, failed_at=failed_at)
        if _wire_size(record.key, record.value, headers) <= STUB_THRESHOLD_BYTES:
            return record.key, record.value, headers, False
    headers = dead_letter_headers(letter, group_id=group_id, failed_at=failed_at, stub=True)
    return _stub_key(record.key), None, headers, True


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _real_producer(config: dict[str, Any]) -> ProducerPort:
    return Producer(config)


def _resolve(future: "asyncio.Future[KafkaError | None]", error: KafkaError | None) -> None:
    if not future.done():
        future.set_result(error)


class KafkaDeadLetterProducer:
    def __init__(
        self,
        config: dict[str, Any],
        *,
        topic: str = DEFAULT_DLQ_TOPIC,
        group_id: str,
        clock: Clock = _utc_now,
        factory: ProducerFactory = _real_producer,
        delivery_timeout_s: float = DEFAULT_DELIVERY_TIMEOUT_MS / 1000,
        wait_margin_s: float = 1.0,
        poll_interval_s: float = 0.005,
        idle_poll_interval_s: float = 0.5,
        flush_timeout_s: float = 5.0,
    ) -> None:
        self._config = {**config, "error_cb": self._on_error}
        self._topic = topic
        self._group_id = group_id
        self._clock = clock
        self._delivery_timeout_s = delivery_timeout_s
        self._wait_margin_s = wait_margin_s
        self._poll_interval_s = poll_interval_s
        self._idle_poll_interval_s = idle_poll_interval_s
        self._flush_timeout_s = flush_timeout_s
        self._producer: ProducerPort | None = factory(self._config)
        self._fatal: KafkaError | None = None
        self._poller: asyncio.Task[None] | None = None

    @property
    def topic(self) -> str:
        return self._topic

    def start(self) -> None:
        """Start the periodic poll(0) task (idempotent; needs the running loop). send() starts it
        too, so a caller that forgets only loses the idle polling."""
        if self._poller is None and self._producer is not None:
            self._poller = asyncio.get_running_loop().create_task(
                self._poll_loop(), name="dlq-producer-poll"
            )

    async def ensure_topic(self, timeout_s: float = 10.0) -> None:
        """Fail fast at startup if the DLQ topic does not exist (auto-creation is off): otherwise
        the first dead letter would wait out its delivery timeout and halt the worker. The
        metadata call blocks, so it runs in a thread."""
        producer = self._require()
        try:
            metadata = await asyncio.to_thread(producer.list_topics, self._topic, timeout_s)
        except KafkaException as error:
            raise DeadLetterTopicError(
                f"DLQ topic {self._topic}: metadata request failed: {error}"
            ) from error
        topic = metadata.topics.get(self._topic)
        if topic is None or topic.error is not None:
            reason = "not found" if topic is None else str(topic.error)
            raise DeadLetterTopicError(f"DLQ topic {self._topic} is not available: {reason}")

    async def send(self, letters: Sequence[DeadLetter]) -> tuple[int, ...]:
        """Produce every letter, then serve delivery reports with poll(0) until each one is
        reported or the delivery timeout (plus the margin) has passed. A letter refused for its
        size (MSG_SIZE_TOO_LARGE, by the client or the broker) is sent again at once as a stub,
        within the same deadline. Returns the indices of the letters not confirmed. Raises
        WorkerFatalError on a fatal producer error."""
        self._raise_if_fatal()
        if not letters:
            return ()
        producer = self._require()
        self.start()
        failed_at = self._clock()
        deadline = time.monotonic() + self._delivery_timeout_s + self._wait_margin_s
        failed, too_large = await self._send_round(
            producer, dict(enumerate(letters)), failed_at, deadline, force_stub=False
        )
        if too_large:
            retry = {index: letters[index] for index in sorted(too_large)}
            failed_again, still_too_large = await self._send_round(
                producer, retry, failed_at, deadline, force_stub=True
            )
            failed |= failed_again | still_too_large
        self._raise_if_fatal()
        return tuple(sorted(failed))

    async def _send_round(
        self,
        producer: ProducerPort,
        letters: dict[int, DeadLetter],
        failed_at: datetime,
        deadline: float,
        *,
        force_stub: bool,
    ) -> tuple[set[int], set[int]]:
        """One produce-and-wait round. Returns (failed, too_large): the indices not confirmed for
        another reason, and those refused for their size while sent in full (a stub refused for
        its size counts as too_large too; the caller then gives up on it)."""
        loop = asyncio.get_running_loop()
        futures: dict[int, asyncio.Future[KafkaError | None]] = {}
        failed: set[int] = set()
        too_large: set[int] = set()
        for index, letter in letters.items():
            future: asyncio.Future[KafkaError | None] = loop.create_future()
            callback = functools.partial(self._on_delivery, loop, future)
            key, value, headers, stub = dead_letter_record(
                letter, group_id=self._group_id, failed_at=failed_at, force_stub=force_stub
            )
            if stub:
                _log.warning(
                    "letter too large for the DLQ: sending a stub",
                    extra={
                        "fields": {
                            "topic": self._topic,
                            "partition": letter.record.partition,
                            "offset": letter.record.offset,
                            "value_bytes": len(letter.record.value or b""),
                        }
                    },
                )
            outcome = await self._produce(producer, key, value, headers, callback)
            if outcome is _Produced.QUEUED:
                futures[index] = future
            elif outcome is _Produced.TOO_LARGE:
                too_large.add(index)
            else:
                failed.add(index)
        while futures:
            producer.poll(0)  # non-blocking; serves the delivery reports on the loop
            if all(future.done() for future in futures.values()):
                break
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(self._poll_interval_s)
        # The reports served by the last poll(0) resolve their futures through
        # call_soon_threadsafe: let those callbacks run before reading the futures, or a delivered
        # letter would count as failed and be sent twice.
        await asyncio.sleep(0)
        for index, future in futures.items():
            if not future.done():
                failed.add(index)
                _log.warning(
                    "DLQ delivery report not received in time",
                    extra={"fields": {"topic": self._topic, "timeout_s": self._delivery_timeout_s}},
                )
                continue
            error = future.result()
            if error is None:
                continue
            if error.code() in _TOO_LARGE:
                too_large.add(index)
            else:
                failed.add(index)
            _log.warning(
                "DLQ delivery failed",
                extra={
                    "fields": {
                        "topic": self._topic,
                        "error": error.str(),
                        "error_code": error.name(),
                        "fatal": error.fatal(),
                    }
                },
            )
            if error.fatal():
                self._fatal = error
        return failed, too_large

    async def close(self) -> None:
        """Flush what is still queued (nothing, normally: every send waits for its reports), in a
        worker thread, bounded so the shutdown stays inside the 30 s grace period. Idempotent."""
        producer, self._producer = self._producer, None
        if producer is None:
            return
        poller, self._poller = self._poller, None
        if poller is not None:
            poller.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await poller
        remaining = await asyncio.to_thread(producer.flush, self._flush_timeout_s)
        _log.info("dlq producer closed", extra={"fields": {"undelivered": remaining}})

    # --- internals -----------------------------------------------------------------------------

    async def _poll_loop(self) -> None:
        while self._producer is not None:
            self._producer.poll(0)  # non-blocking; never poll with a timeout on the loop
            await asyncio.sleep(self._idle_poll_interval_s)

    def _require(self) -> ProducerPort:
        if self._producer is None:
            raise WorkerFatalError("DLQ producer used after close")
        return self._producer

    async def _produce(
        self,
        producer: ProducerPort,
        key: bytes | None,
        value: bytes | None,
        headers: list[Header],
        callback: DeliveryCallback,
    ) -> "_Produced":
        wire: WireHeaders = list(headers)
        for attempt in range(_BUFFER_RETRIES + 1):
            try:
                producer.produce(self._topic, value, key, on_delivery=callback, headers=wire)
                return _Produced.QUEUED
            except BufferError:
                # librdkafka's local queue is full: serve reports to free room, then yield.
                producer.poll(0)
                if attempt < _BUFFER_RETRIES:
                    await asyncio.sleep(self._poll_interval_s)
            except KafkaException as error:
                # MSG_SIZE_TOO_LARGE: record-caused, sent again as a stub. Anything else (e.g. an
                # unknown topic): retried by the worker, then a halt.
                kafka_error = error.args[0] if error.args else None
                if not isinstance(kafka_error, KafkaError):
                    kafka_error = None
                name = kafka_error.name() if kafka_error is not None else "unknown"
                _log.warning(
                    "DLQ produce refused",
                    extra={"fields": {"topic": self._topic, "error_code": name}},
                )
                if kafka_error is not None and kafka_error.code() in _TOO_LARGE:
                    return _Produced.TOO_LARGE
                return _Produced.FAILED
        _log.warning("DLQ producer queue full", extra={"fields": {"topic": self._topic}})
        return _Produced.FAILED

    @staticmethod
    def _on_delivery(
        loop: asyncio.AbstractEventLoop,
        future: "asyncio.Future[KafkaError | None]",
        error: KafkaError | None,
        _message: Any,
    ) -> None:
        """Runs inside poll() (on the loop) or flush() (in a worker thread). Must never raise."""
        # RuntimeError: the loop is closed, so nobody waits for this report any more.
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(_resolve, future, error)

    def _on_error(self, error: KafkaError) -> None:
        # Mostly transient (broker down): librdkafka reconnects by itself. Served by poll().
        if error.fatal():
            self._fatal = error
        _log.warning(
            "kafka producer error",
            extra={
                "fields": {"error": error.str(), "error_code": error.name(), "fatal": error.fatal()}
            },
        )

    def _raise_if_fatal(self) -> None:
        if self._fatal is not None:
            raise WorkerFatalError(f"fatal DLQ producer error: {self._fatal.name()}")

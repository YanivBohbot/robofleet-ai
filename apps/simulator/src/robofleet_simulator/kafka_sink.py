"""KafkaSink: the TelemetrySink adapter that publishes to `robot.telemetry.v1` (P1-09, ADR-0013).

Design (Phase 1 spike, event-architecture.md §3-4):
- The classic `confluent_kafka.Producer`, not `AIOProducer`: the spike measured 100 ms to 2 s of
  extra buffering with `AIOProducer`. `produce()` only enqueues into librdkafka, so it is safe to
  call from the event loop; a periodic `poll(0)` task serves the delivery callbacks.
- `acks=all` + idempotence: no duplicates or reordering from producer retries. Delivery stays
  at-least-once end to end (a restarted simulator re-sends; consumers dedupe on event_id).
- Key = robot_id, so one robot's events keep their order on one partition. Heartbeats share the
  topic and the key with telemetry.
- Headers `event_type`, `schema_version`, `correlation_id` are copied from the envelope so routers
  and DLQ tools need not parse the body. The body is sent byte for byte; it stays the source of
  truth.
- `close()` stops the poll task, then runs `flush()` in a worker thread. Undelivered or failed
  messages raise `KafkaDeliveryError`: a run never ends "successfully" with lost events.
"""

import asyncio
import contextlib
import json
import logging
from collections.abc import Callable
from typing import Any, Protocol

from confluent_kafka import KafkaError, Message

from .logs import get_logger

TELEMETRY_TOPIC = "robot.telemetry.v1"
_HEADER_FIELDS = ("event_type", "schema_version", "correlation_id")

# The stub types Message as generic; the runtime class is not subscriptable, hence the string.
DeliveryCallback = Callable[[KafkaError | None, "Message[Any, Any]"], None]
Headers = list[tuple[str, str | bytes | None]]

_log = get_logger("kafka")


class ProducerPort(Protocol):
    """The part of `confluent_kafka.Producer` the sink uses (injectable for unit tests)."""

    def produce(
        self,
        topic: str,
        value: str | bytes | None = None,
        key: str | bytes | None = None,
        *,
        on_delivery: DeliveryCallback | None = None,
        headers: Headers | None = None,
    ) -> None: ...

    def poll(self, timeout: float = -1) -> int: ...

    def flush(self, timeout: float = -1) -> int: ...

    def list_topics(self, topic: str | None = None, timeout: float = -1) -> Any: ...

    def __len__(self) -> int: ...


class KafkaSinkError(Exception):
    """The sink cannot publish (topic missing, queue full for too long, fatal producer error)."""


class KafkaDeliveryError(KafkaSinkError):
    """At close, some messages failed delivery or were still undelivered after the flush."""


def producer_config(bootstrap_servers: str, client_id: str) -> dict[str, Any]:
    """librdkafka settings (event-architecture.md §4). Bootstrap with 127.0.0.1, not localhost:
    on Windows localhost resolves to ::1 first and each connection loses about 2 s (ADR-0013)."""
    return {
        "bootstrap.servers": bootstrap_servers,
        "client.id": client_id,
        "acks": "all",
        "enable.idempotence": True,
        # Small batching window; latency tuning is tracked in ADR-0013 (finding 7).
        "linger.ms": 5,
        # librdkafka's own logs go through our JSON logger (served by poll()).
        "logger": logging.getLogger("robofleet_simulator.librdkafka"),
    }


def _headers(value: bytes) -> Headers:
    """Read the three header fields from the envelope without touching the bytes sent."""
    try:
        envelope = json.loads(value)
        fields = [envelope[name] for name in _HEADER_FIELDS]
    except (ValueError, TypeError, KeyError) as error:
        raise KafkaSinkError(f"value is not an event envelope: {error!r}") from error
    if not all(isinstance(field, str) for field in fields):
        raise KafkaSinkError("value is not an event envelope: header fields must be strings")
    return [
        (name, field.encode("utf-8")) for name, field in zip(_HEADER_FIELDS, fields, strict=True)
    ]


class KafkaSink:
    def __init__(
        self,
        producer: ProducerPort,
        *,
        topic: str = TELEMETRY_TOPIC,
        poll_interval_s: float = 0.05,
        max_buffer_retries: int = 100,
        buffer_retry_delay_s: float = 0.01,
        flush_timeout_s: float = 15.0,
    ) -> None:
        self._producer = producer
        self._topic = topic
        self._poll_interval_s = poll_interval_s
        self._max_buffer_retries = max_buffer_retries
        self._buffer_retry_delay_s = buffer_retry_delay_s
        self._flush_timeout_s = flush_timeout_s
        self._poller: asyncio.Task[None] | None = None
        self._fatal: KafkaError | None = None
        self._first_error: str | None = None
        self.delivered = 0
        self.failed = 0

    async def ensure_topic(self, timeout_s: float = 10.0) -> int:
        """Fail fast if the broker is unreachable or the topic does not exist (auto-create is off
        in compose). Returns the partition count. Metadata calls block, so they run in a thread."""
        try:
            metadata = await asyncio.to_thread(self._producer.list_topics, self._topic, timeout_s)
        except Exception as error:  # KafkaException: broker unreachable within the timeout
            raise KafkaSinkError(f"Kafka metadata request failed: {error}") from error
        topic = metadata.topics.get(self._topic)
        if topic is None or topic.error is not None:
            reason = "not found" if topic is None else str(topic.error)
            raise KafkaSinkError(f"topic {self._topic} is not available: {reason}")
        partitions = len(topic.partitions)
        _log.info(
            "kafka topic ready", extra={"fields": {"topic": self._topic, "partitions": partitions}}
        )
        return partitions

    async def send(self, key: str, value: bytes) -> None:
        self._raise_if_broken()
        headers = _headers(value)
        self._start_poller()
        for attempt in range(self._max_buffer_retries + 1):
            try:
                self._producer.produce(
                    self._topic, value, key, on_delivery=self._on_delivery, headers=headers
                )
                return
            except BufferError:
                # librdkafka's local queue is full: serve callbacks to free room, then yield.
                self._producer.poll(0)
                if attempt < self._max_buffer_retries:
                    await asyncio.sleep(self._buffer_retry_delay_s)
        raise KafkaSinkError(
            f"producer queue full after {self._max_buffer_retries} retries "
            f"({len(self._producer)} messages queued)"
        )

    async def close(self) -> None:
        poller_error = await self._stop_poller()
        remaining = await asyncio.to_thread(self._producer.flush, self._flush_timeout_s)
        _log.info(
            "kafka producer closed",
            extra={
                "fields": {
                    "delivered": self.delivered,
                    "failed": self.failed,
                    "undelivered": remaining,
                }
            },
        )
        if poller_error is not None:
            raise KafkaSinkError(f"delivery poll task failed: {poller_error!r}") from poller_error
        if remaining or self.failed:
            first = f"; first error: {self._first_error}" if self._first_error else ""
            raise KafkaDeliveryError(
                f"{self.failed} message(s) failed delivery, {remaining} message(s) undelivered "
                f"after a {self._flush_timeout_s} s flush{first}"
            )

    # --- internals -----------------------------------------------------------------------------

    def _on_delivery(self, error: KafkaError | None, message: "Message[Any, Any]") -> None:
        """Runs inside poll()/flush(). Must never raise: it only counts and logs."""
        if error is None:
            self.delivered += 1
            return
        self.failed += 1
        if self._first_error is None:
            self._first_error = f"{'fatal ' if error.fatal() else ''}{error.name()}: {error.str()}"
        if error.fatal():
            self._fatal = error
        _log.error(
            "kafka delivery failed",
            extra={
                "fields": {
                    "error": error.str(),
                    "error_code": error.name(),
                    "fatal": error.fatal(),
                    "topic": message.topic(),
                }
            },
        )

    def _raise_if_broken(self) -> None:
        if self._fatal is not None:
            raise KafkaSinkError(f"fatal producer error: {self._fatal.str()}")
        if self._poller is not None and self._poller.done() and not self._poller.cancelled():
            error = self._poller.exception()
            raise KafkaSinkError(f"delivery poll task stopped: {error!r}") from error

    def _start_poller(self) -> None:
        if self._poller is None:
            self._poller = asyncio.get_running_loop().create_task(
                self._poll_loop(), name="kafka-sink-poll"
            )

    async def _poll_loop(self) -> None:
        while True:
            self._producer.poll(0)  # non-blocking; never poll with a timeout on the loop
            await asyncio.sleep(self._poll_interval_s)

    async def _stop_poller(self) -> BaseException | None:
        """Cancel and await the poll task, so callbacks never run on two threads at once."""
        poller, self._poller = self._poller, None
        if poller is None:
            return None
        if poller.done():
            return None if poller.cancelled() else poller.exception()
        poller.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await poller
        return None

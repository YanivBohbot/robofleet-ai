"""DLQ producer adapter (Phase 2 step H4): the header contract and the delivery handling, with a
fake of the classic `confluent_kafka.Producer`. The real broker is covered by
test_telemetry_integration.py."""

import asyncio
import dataclasses
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from confluent_kafka import KafkaError, KafkaException
from worker_fakes import TOPIC, record

from robofleet_telemetry_worker.external_systems import (
    DeadLetter,
    DeadLetterClass,
    DeadLetterUnavailableError,
    WorkerFatalError,
)
from robofleet_telemetry_worker.rejected_messages import (
    DLQ_HEADERS,
    MAX_ERROR_MESSAGE_CHARS,
    MESSAGE_MAX_BYTES,
    DeadLetterTopicError,
    KafkaDeadLetterProducer,
    dead_letter_headers,
    producer_config,
)

FAILED_AT = datetime(2026, 12, 22, 10, 15, 30, 123456, tzinfo=UTC)
GROUP = "telemetry-ingest"
DLQ_TOPIC = "dlq.telemetry-ingest"


def _letter(
    offset: int = 7,
    *,
    value: bytes | None = b'{"broken": ',
    key: bytes | None = b"rbt-a",
    headers: tuple[tuple[str, bytes | None], ...] = (),
    message: str = "not JSON: JSONDecodeError",
    error_class: DeadLetterClass = DeadLetterClass.INVALID_RECORD,
    headers_dropped: bool = False,
) -> DeadLetter:
    original = record(value, offset, partition=2, key=key, headers=headers)
    return DeadLetter(
        record=dataclasses.replace(original, headers_dropped=headers_dropped),
        error_class=error_class,
        error_message=message,
    )


# --- the header contract (docs/contracts/asyncapi.yaml, DeadLetter) ----------------------------


def test_the_dlq_headers_follow_the_contract() -> None:
    headers = dead_letter_headers(
        _letter(headers=(("event_type", b"robot.telemetry.received"), ("trace", None))),
        group_id=GROUP,
        failed_at=FAILED_AT,
    )

    assert headers == [
        ("event_type", b"robot.telemetry.received"),  # the original headers first, unchanged
        ("trace", None),
        ("error.class", b"invalid_record"),
        ("error.message", b"not JSON: JSONDecodeError"),
        ("original.topic", TOPIC.encode()),
        ("original.partition", b"2"),
        ("original.offset", b"7"),
        ("failed_at", b"2026-12-22T10:15:30.123Z"),
        ("consumer.group", GROUP.encode()),
    ]
    assert DLQ_HEADERS == (
        "error.class",
        "error.message",
        "original.topic",
        "original.partition",
        "original.offset",
        "failed_at",
        "consumer.group",
    )


def test_original_headers_that_reuse_a_dlq_header_name_are_dropped() -> None:
    # An untrusted producer (or a record dead-lettered again after a replay) must not be able to
    # plant its own error.class or original.offset: each DLQ header appears exactly once.
    planted = (("error.class", b"forged"), ("original.offset", b"0"), ("keep", b"1"))
    headers = dead_letter_headers(_letter(headers=planted), group_id=GROUP, failed_at=FAILED_AT)

    names = [name for name, _value in headers]
    assert all(names.count(name) == 1 for name in DLQ_HEADERS)
    assert ("keep", b"1") in headers
    assert dict(headers)["error.class"] == b"invalid_record"
    assert dict(headers)["original.offset"] == b"7"


def test_the_error_message_header_is_capped_and_printable_ascii() -> None:
    message = "schema validation failed: payload.xé\n" + "y" * 2000
    headers = dict(
        dead_letter_headers(_letter(message=message), group_id=GROUP, failed_at=FAILED_AT)
    )

    text = headers["error.message"]
    assert text is not None
    assert len(text) == MAX_ERROR_MESSAGE_CHARS
    assert text.endswith(b"...")
    assert text.decode("ascii").isprintable()
    assert b"payload.x?" in text


def test_unreadable_original_headers_are_flagged_and_the_flag_cannot_be_planted() -> None:
    # Security review N1 of H4: headers the consumer could not convert are dropped (the record
    # still reaches the DLQ) and flagged; a producer cannot plant the flag or the stub headers.
    planted = (
        ("original.headers.dropped", b"false"),
        ("original.truncated", b"false"),
        ("original.value.bytes", b"1"),
        ("original.key.bytes", b"1"),
    )
    flagged = dead_letter_headers(
        _letter(headers_dropped=True), group_id=GROUP, failed_at=FAILED_AT
    )
    clean = dead_letter_headers(_letter(headers=planted), group_id=GROUP, failed_at=FAILED_AT)

    assert ("original.headers.dropped", b"true") in flagged
    assert [name for name, _ in clean] == list(DLQ_HEADERS)


def test_each_error_class_has_its_wire_value() -> None:
    assert [c.value for c in DeadLetterClass] == [
        "invalid_record",
        "history_document_rejected",
        "live_write_rejected",
    ]


# --- the producer --------------------------------------------------------------------------------

Delivery = Callable[[KafkaError | None, Any], None]


class FakeMetadata:
    def __init__(self, topics: dict[str, Any]) -> None:
        self.topics = topics


class FakeTopic:
    def __init__(self, error: Any = None) -> None:
        self.error = error
        self.partitions = {0: object()}


class FakeProducer:
    """The part of `confluent_kafka.Producer` the adapter uses. Delivery reports are queued at
    produce() and served by poll()/flush(), like librdkafka."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.produced: list[dict[str, Any]] = []
        self.reports: list[tuple[Delivery, KafkaError | None]] = []
        self.polls = 0
        self.flushes: list[float] = []
        self.flush_threads: list[str] = []
        self.deliver = True  # False: reports never come (a broker that never answers)
        self.delivery_error: KafkaError | None = None
        self.raise_on_produce: list[BaseException] = []
        self.topics: dict[str, Any] = {DLQ_TOPIC: FakeTopic()}

        # Like librdkafka's message.max.bytes check at produce() (None: no check), and a broker
        # that refuses records above a size in the delivery report (None: never).
        self.max_value_bytes: int | None = None
        self.broker_max_value_bytes: int | None = None

    def produce(
        self,
        topic: str,
        value: bytes | None = None,
        key: bytes | None = None,
        *,
        on_delivery: Delivery | None = None,
        headers: list[tuple[str, str | bytes | None]] | None = None,
    ) -> None:
        if self.raise_on_produce:
            raise self.raise_on_produce.pop(0)
        size = len(value or b"")
        if self.max_value_bytes is not None and size > self.max_value_bytes:
            raise KafkaException(KafkaError(KafkaError.MSG_SIZE_TOO_LARGE))
        self.produced.append({"topic": topic, "value": value, "key": key, "headers": headers})
        error = self.delivery_error
        if self.broker_max_value_bytes is not None and size > self.broker_max_value_bytes:
            error = KafkaError(KafkaError.MSG_SIZE_TOO_LARGE)
        if self.deliver and on_delivery is not None:
            self.reports.append((on_delivery, error))

    def poll(self, timeout: float = -1) -> int:
        self.polls += 1
        return self._serve()

    def flush(self, timeout: float = -1) -> int:
        self.flushes.append(timeout)
        self.flush_threads.append(threading.current_thread().name)
        self._serve()
        return 0

    def list_topics(self, topic: str | None = None, timeout: float = -1) -> FakeMetadata:
        return FakeMetadata(self.topics)

    def _serve(self) -> int:
        reports, self.reports = self.reports, []
        for callback, error in reports:
            callback(error, object())
        return len(reports)


def _producer(fake: FakeProducer, **kwargs: Any) -> KafkaDeadLetterProducer:
    def factory(config: dict[str, Any]) -> FakeProducer:
        fake.config = config
        return fake

    return KafkaDeadLetterProducer(
        {"bootstrap.servers": "127.0.0.1:9092"},
        topic=DLQ_TOPIC,
        group_id=GROUP,
        clock=lambda: FAILED_AT,
        factory=factory,
        poll_interval_s=0.001,
        **kwargs,
    )


def test_producer_config_is_acks_all_idempotent_with_a_bounded_delivery_timeout() -> None:
    config = producer_config("127.0.0.1:9092", "client-1", delivery_timeout_ms=5000)
    assert config["acks"] == "all"
    assert config["enable.idempotence"] is True
    assert config["message.timeout.ms"] == 5000
    assert config["bootstrap.servers"] == "127.0.0.1:9092"
    # Room for an original record of up to the broker's default 1 MiB plus the DLQ headers.
    assert config["message.max.bytes"] >= 1_048_588 + 4096


def test_send_produces_the_original_key_and_bytes_and_waits_for_the_delivery_report() -> None:
    fake = FakeProducer({})
    letter = _letter(headers=(("trace", b"t-1"),))

    async def scenario() -> tuple[int, ...]:
        producer = _producer(fake)
        try:
            return await producer.send([letter])
        finally:
            await producer.close()

    failed = asyncio.run(scenario())

    assert failed == ()
    [produced] = fake.produced
    assert produced["topic"] == DLQ_TOPIC
    assert produced["key"] == b"rbt-a"
    assert produced["value"] == b'{"broken": '  # byte for byte
    assert produced["headers"] == dead_letter_headers(letter, group_id=GROUP, failed_at=FAILED_AT)
    assert fake.polls >= 1  # the delivery report was served by poll(0) on the loop


def test_a_failed_delivery_is_reported_by_index() -> None:
    fake = FakeProducer({})
    fake.delivery_error = KafkaError(KafkaError.UNKNOWN_TOPIC_OR_PART)

    async def scenario() -> tuple[int, ...]:
        return await _producer(fake).send([_letter(1), _letter(2)])

    assert asyncio.run(scenario()) == (0, 1)


def test_a_delivery_report_that_never_comes_counts_as_failed_after_the_timeout() -> None:
    fake = FakeProducer({})
    fake.deliver = False

    async def scenario() -> tuple[int, ...]:
        return await _producer(fake, delivery_timeout_s=0.05, wait_margin_s=0.0).send([_letter()])

    assert asyncio.run(asyncio.wait_for(scenario(), timeout=5)) == (0,)


def test_a_produce_error_fails_that_letter_only() -> None:
    fake = FakeProducer({})
    fake.raise_on_produce = [KafkaException(KafkaError(KafkaError._UNKNOWN_TOPIC))]

    async def scenario() -> tuple[int, ...]:
        return await _producer(fake).send([_letter(1), _letter(2)])

    assert asyncio.run(scenario()) == (0,)
    assert len(fake.produced) == 1


# --- letters too large for the DLQ (security review S2 of H4) ------------------------------------
# A compressed record can decompress to far more than the DLQ accepts. Sent as is, it would be
# refused on every retry and halt the worker on every restart: it goes as a stub instead.


def _send_one(fake: FakeProducer, letter: DeadLetter) -> tuple[int, ...]:
    async def scenario() -> tuple[int, ...]:
        producer = _producer(fake)
        try:
            return await producer.send([letter])
        finally:
            await producer.close()

    return asyncio.run(scenario())


def _assert_stub(produced: dict[str, Any], *, value_bytes: int) -> dict[str, Any]:
    headers = dict(produced["headers"])
    assert produced["value"] is None
    assert "trace" not in headers  # the original headers are dropped
    assert headers["original.truncated"] == b"true"
    assert headers["original.value.bytes"] == str(value_bytes).encode()
    assert all(name in headers for name in DLQ_HEADERS)
    assert headers["error.message"].endswith(b"[original too large for the DLQ: stub]")
    return headers


def test_a_value_larger_than_the_dlq_accepts_is_sent_as_a_stub() -> None:
    fake = FakeProducer({})
    big = b"x" * (MESSAGE_MAX_BYTES + 100_000)

    assert _send_one(fake, _letter(value=big, headers=(("trace", b"t"),))) == ()

    [produced] = fake.produced  # never tried with the full value
    headers = _assert_stub(produced, value_bytes=len(big))
    assert produced["key"] == b"rbt-a"  # a short key is kept: H8 replays with it
    assert "original.key.bytes" not in headers


def test_huge_headers_or_a_huge_key_also_make_a_stub_without_the_key() -> None:
    fake = FakeProducer({})
    letter = _letter(key=b"k" * 5000, headers=(("trace", b"h" * MESSAGE_MAX_BYTES),))

    assert _send_one(fake, letter) == ()

    [produced] = fake.produced
    headers = _assert_stub(produced, value_bytes=len(b'{"broken": '))
    assert produced["key"] is None
    assert headers["original.key.bytes"] == b"5000"


def test_a_letter_the_client_refuses_for_its_size_is_sent_again_as_a_stub() -> None:
    fake = FakeProducer({})
    fake.max_value_bytes = 5  # the estimate let it through, librdkafka did not

    assert _send_one(fake, _letter(headers=(("trace", b"t"),))) == ()

    [produced] = fake.produced
    _assert_stub(produced, value_bytes=len(b'{"broken": '))


def test_a_letter_the_broker_refuses_for_its_size_is_sent_again_as_a_stub() -> None:
    fake = FakeProducer({})
    fake.broker_max_value_bytes = 5  # e.g. the topic's max.message.bytes was lowered

    assert _send_one(fake, _letter(headers=(("trace", b"t"),))) == ()

    first, second = fake.produced
    assert first["value"] == b'{"broken": '
    _assert_stub(second, value_bytes=len(b'{"broken": '))


def test_a_stub_that_still_fails_is_reported_as_failed() -> None:
    fake = FakeProducer({})
    fake.raise_on_produce = [
        KafkaException(KafkaError(KafkaError.MSG_SIZE_TOO_LARGE)),
        KafkaException(KafkaError(KafkaError.MSG_SIZE_TOO_LARGE)),
    ]

    assert _send_one(fake, _letter()) == (0,)
    assert fake.produced == []


def test_the_dlq_producer_compresses_with_zstd() -> None:
    config = producer_config("127.0.0.1:9092", "client-1")
    assert config["compression.type"] == "zstd"


def test_a_full_local_queue_is_polled_and_retried() -> None:
    fake = FakeProducer({})
    fake.raise_on_produce = [BufferError("queue full"), BufferError("queue full")]

    async def scenario() -> tuple[int, ...]:
        return await _producer(fake).send([_letter()])

    assert asyncio.run(scenario()) == ()
    assert len(fake.produced) == 1


def test_a_fatal_producer_error_halts_the_worker() -> None:
    fake = FakeProducer({})

    async def scenario() -> None:
        producer = _producer(fake)
        error_cb = fake.config["error_cb"]
        error_cb(KafkaError(KafkaError._FATAL, "fenced", fatal=True))
        await producer.send([_letter()])

    with pytest.raises(WorkerFatalError, match="fatal DLQ producer error"):
        asyncio.run(scenario())


def test_send_before_the_loop_starts_is_not_needed_and_an_empty_send_does_nothing() -> None:
    fake = FakeProducer({})
    assert asyncio.run(_producer(fake).send([])) == ()
    assert fake.produced == []


def test_close_flushes_in_a_worker_thread() -> None:
    fake = FakeProducer({})

    async def scenario() -> None:
        producer = _producer(fake, flush_timeout_s=3.0)
        await producer.close()
        await producer.close()  # idempotent

    asyncio.run(scenario())
    assert fake.flushes == [3.0]
    assert fake.flush_threads[0] != threading.main_thread().name


def test_ensure_topic_fails_when_the_dlq_topic_is_missing() -> None:
    fake = FakeProducer({})
    fake.topics = {}

    with pytest.raises(DeadLetterTopicError, match=r"dlq\.telemetry-ingest"):
        asyncio.run(_producer(fake).ensure_topic())


def test_ensure_topic_passes_when_the_topic_exists() -> None:
    asyncio.run(_producer(FakeProducer({})).ensure_topic())


def test_dead_letter_unavailable_is_the_retryable_error() -> None:
    assert not issubclass(DeadLetterUnavailableError, WorkerFatalError)


def test_a_periodic_poll_serves_the_producer_while_idle_and_stops_at_close() -> None:
    # Between dead letters, librdkafka's error callbacks (a fatal error included) and its logs are
    # served by a periodic poll(0) on the loop, never a blocking poll.
    fake = FakeProducer({})

    async def scenario() -> tuple[int, int]:
        producer = _producer(fake, idle_poll_interval_s=0.01)
        producer.start()
        producer.start()  # idempotent
        await asyncio.sleep(0.1)
        idle = fake.polls
        await producer.close()
        after_close = fake.polls
        await asyncio.sleep(0.05)
        assert fake.polls == after_close  # the poll task is gone before flush() runs
        return idle, after_close

    idle, _after_close = asyncio.run(scenario())
    assert idle >= 3


def test_a_fatal_error_served_while_idle_halts_the_next_send() -> None:
    fake = FakeProducer({})

    async def scenario() -> None:
        producer = _producer(fake, idle_poll_interval_s=0.01)
        producer.start()
        fake.config["error_cb"](KafkaError(KafkaError._FATAL, "fenced", fatal=True))
        try:
            await producer.send([_letter()])
        finally:
            await producer.close()

    with pytest.raises(WorkerFatalError, match="fatal DLQ producer error"):
        asyncio.run(scenario())

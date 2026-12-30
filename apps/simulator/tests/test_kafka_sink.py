"""KafkaSink unit tests, with a fake producer (no broker). The real broker is covered by
test_kafka_integration.py (Testcontainers, `-m integration`)."""

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from confluent_kafka import KafkaError
from simulator_fakes import FakeProducer

from robofleet_simulator.kafka_sink import (
    TELEMETRY_TOPIC,
    KafkaDeliveryError,
    KafkaSink,
    KafkaSinkError,
    producer_config,
)


def _event(robot_id: str = "rbt-sim-amr-0001", sequence: int = 0) -> bytes:
    """Canonical-looking envelope bytes (sorted keys, compact), like events.serialize."""
    envelope = {
        "aggregate_id": robot_id,
        "aggregate_type": "robot",
        "causation_id": None,
        "correlation_id": "0194d1c0-5e00-7000-8000-000000000001",
        "event_id": "0194d1c0-5e00-7000-8000-000000000002",
        "event_type": "robot.heartbeat.received",
        "occurred_at": "2026-01-01T08:00:00.000Z",
        "payload": {"robot_id": robot_id, "sequence": sequence},
        "producer": {"instance_id": "sim-1", "service": "python-simulator", "version": "0.1.0"},
        "schema_version": "1.0",
    }
    return json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode()


def _sink(producer: FakeProducer, **kwargs: Any) -> KafkaSink:
    return KafkaSink(producer, poll_interval_s=0.001, buffer_retry_delay_s=0.0, **kwargs)


def _run_sends(sink: KafkaSink, messages: list[tuple[str, bytes]]) -> None:
    async def scenario() -> None:
        for key, value in messages:
            await sink.send(key, value)
        await sink.close()

    asyncio.run(scenario())


def test_producer_config_is_reliable_and_targets_ipv4() -> None:
    config = producer_config("127.0.0.1:9092", client_id="sim-1")
    assert config["bootstrap.servers"] == "127.0.0.1:9092"
    assert config["acks"] == "all"
    assert config["enable.idempotence"] is True
    assert config["client.id"] == "sim-1"


def test_send_uses_the_telemetry_topic_robot_id_key_and_unchanged_bytes() -> None:
    producer = FakeProducer()
    value = _event("rbt-sim-amr-0002")
    _run_sends(_sink(producer), [("rbt-sim-amr-0002", value)])

    [record] = producer.produced
    assert record["topic"] == TELEMETRY_TOPIC == "robot.telemetry.v1"
    assert record["key"] == "rbt-sim-amr-0002"
    assert record["value"] is value  # the body is passed through, never re-serialized


def test_headers_copy_event_type_schema_version_and_correlation_id_from_the_body() -> None:
    producer = FakeProducer()
    _run_sends(_sink(producer), [("rbt-sim-amr-0001", _event())])

    assert producer.produced[0]["headers"] == [
        ("event_type", b"robot.heartbeat.received"),
        ("schema_version", b"1.0"),
        ("correlation_id", b"0194d1c0-5e00-7000-8000-000000000001"),
    ]


def test_a_value_that_is_not_an_envelope_is_refused() -> None:
    producer = FakeProducer()
    with pytest.raises(KafkaSinkError, match="envelope"):
        _run_sends(_sink(producer), [("rbt-sim-amr-0001", b'{"event_type": 1}')])
    assert producer.produced == []


def test_buffer_full_is_retried_after_serving_callbacks() -> None:
    producer = FakeProducer(buffer_errors=3)
    sink = _sink(producer, max_buffer_retries=5)
    _run_sends(sink, [("rbt-sim-amr-0001", _event())])

    assert len(producer.produced) == 1
    assert producer.polls >= 3  # poll(0) between attempts frees queue space
    assert sink.delivered == 1


def test_buffer_full_beyond_the_retry_budget_raises() -> None:
    producer = FakeProducer(buffer_errors=10)
    with pytest.raises(KafkaSinkError, match="queue full"):
        _run_sends(_sink(producer, max_buffer_retries=3), [("rbt-sim-amr-0001", _event())])
    assert producer.produced == []


def test_the_poll_task_serves_delivery_callbacks_while_running() -> None:
    producer = FakeProducer()
    sink = _sink(producer)

    async def scenario() -> int:
        await sink.send("rbt-sim-amr-0001", _event())
        for _ in range(50):
            if sink.delivered:
                break
            await asyncio.sleep(0.001)
        delivered_before_close = sink.delivered
        await sink.close()
        return delivered_before_close

    assert asyncio.run(scenario()) == 1
    assert producer.polls >= 1


def test_close_flushes_with_the_configured_timeout() -> None:
    producer = FakeProducer()
    sink = _sink(producer, flush_timeout_s=7.5)
    _run_sends(sink, [("rbt-sim-amr-0001", _event(sequence=i)) for i in range(3)])

    assert producer.flush_timeouts == [7.5]
    assert (sink.delivered, sink.failed) == (3, 0)


def test_close_raises_when_messages_remain_undelivered() -> None:
    producer = FakeProducer(flush_leaves=2)
    with pytest.raises(KafkaDeliveryError, match="2 message"):
        _run_sends(_sink(producer), [("rbt-sim-amr-0001", _event())])


def test_delivery_errors_are_counted_and_reported_at_close() -> None:
    producer = FakeProducer(delivery_errors=[KafkaError(KafkaError._MSG_TIMED_OUT)])
    sink = _sink(producer)
    with pytest.raises(KafkaDeliveryError, match=r"1 message.*failed"):
        _run_sends(sink, [("rbt-sim-amr-0001", _event(sequence=i)) for i in range(3)])
    assert (sink.delivered, sink.failed) == (2, 1)


def test_a_fatal_producer_error_stops_further_sends() -> None:
    fatal = KafkaError(KafkaError._FATAL, "producer fenced", fatal=True)
    producer = FakeProducer(delivery_errors=[fatal])
    sink = _sink(producer)

    async def scenario() -> None:
        await sink.send("rbt-sim-amr-0001", _event(sequence=0))
        producer.poll(0)  # deliver the fatal error
        try:
            await sink.send("rbt-sim-amr-0001", _event(sequence=1))
        finally:
            await sink.close()

    with pytest.raises(KafkaSinkError, match="fatal"):
        asyncio.run(scenario())
    assert len(producer.produced) == 1


def test_ensure_topic_accepts_an_existing_topic() -> None:
    producer = FakeProducer(
        topics={TELEMETRY_TOPIC: SimpleNamespace(error=None, partitions={0: None, 1: None})}
    )
    assert asyncio.run(_sink(producer).ensure_topic(timeout_s=1.0)) == 2


@pytest.mark.parametrize(
    "topics",
    [
        {},
        {TELEMETRY_TOPIC: SimpleNamespace(error=KafkaError(KafkaError.UNKNOWN_TOPIC_OR_PART))},
    ],
)
def test_ensure_topic_fails_loudly_when_the_topic_is_missing(topics: dict[str, Any]) -> None:
    producer = FakeProducer(topics=topics)
    with pytest.raises(KafkaSinkError, match=r"robot\.telemetry\.v1"):
        asyncio.run(_sink(producer).ensure_topic(timeout_s=1.0))

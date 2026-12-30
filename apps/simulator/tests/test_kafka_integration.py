"""KafkaSink against a real broker (Testcontainers, `uv run pytest -m integration`, needs Docker).

The broker is `apache/kafka:4.4.0`, the image infrastructure/compose runs. testcontainers'
`KafkaContainer` cannot start it: that class drives the Confluent `cp-kafka` image
(`/etc/confluent/docker/*` scripts) and `with_kraft()` rejects tags below 7.0.0. So a generic
`DockerContainer` is configured like compose: single-node KRaft, auto-create off, the topic
created explicitly with 3 partitions.

`NewTopic` is imported from its documented path, `confluent_kafka.admin`; that package re-imports
it from `cimpl` without listing it in `__all__`, which mypy strict (no implicit re-export) flags.
"""

import asyncio
import json
import socket
import time
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from confluent_kafka import Consumer, KafkaException, Producer
from confluent_kafka.admin import AdminClient, NewTopic  # type: ignore[attr-defined]
from pydantic import BaseModel
from testcontainers.core.container import DockerContainer

from robofleet_contracts.events.robot_heartbeat_received_v1_schema import RobotHeartbeatReceived
from robofleet_contracts.events.robot_telemetry_received_v1_schema import RobotTelemetryReceived
from robofleet_simulator.engine import Simulation
from robofleet_simulator.event_outputs import InMemorySink
from robofleet_simulator.kafka_sink import (
    TELEMETRY_TOPIC,
    KafkaSink,
    KafkaSinkError,
    producer_config,
)
from robofleet_simulator.scenario import load_scenario

pytestmark = pytest.mark.integration

KAFKA_IMAGE = "apache/kafka:4.4.0"  # keep in step with infrastructure/compose/compose.yaml
SCENARIO = Path(__file__).resolve().parents[1] / "scenarios" / "warehouse-1.yaml"
RUN_S = 2.0
EXPECTED = 30  # 5 robots x (4 telemetry + 2 heartbeats) in 2 s

MODELS: dict[str, type[BaseModel]] = {
    "robot.telemetry.received": RobotTelemetryReceived,
    "robot.heartbeat.received": RobotHeartbeatReceived,
}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture(scope="module")
def bootstrap() -> Iterator[str]:
    # Same port inside and outside the container, so the advertised address works for the host
    # client and for the broker itself; 127.0.0.1, not localhost (ADR-0013).
    port = _free_port()
    container = DockerContainer(KAFKA_IMAGE).with_envs(
        KAFKA_NODE_ID="1",
        KAFKA_PROCESS_ROLES="broker,controller",
        KAFKA_LISTENERS=f"PLAINTEXT://:{port},CONTROLLER://:9093",
        KAFKA_ADVERTISED_LISTENERS=f"PLAINTEXT://127.0.0.1:{port}",
        KAFKA_LISTENER_SECURITY_PROTOCOL_MAP="CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT",
        KAFKA_CONTROLLER_LISTENER_NAMES="CONTROLLER",
        KAFKA_CONTROLLER_QUORUM_VOTERS="1@localhost:9093",
        KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR="1",
        KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR="1",
        KAFKA_TRANSACTION_STATE_LOG_MIN_ISR="1",
        KAFKA_SHARE_COORDINATOR_STATE_TOPIC_REPLICATION_FACTOR="1",
        KAFKA_SHARE_COORDINATOR_STATE_TOPIC_MIN_ISR="1",
        KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS="0",
        KAFKA_AUTO_CREATE_TOPICS_ENABLE="false",
        KAFKA_HEAP_OPTS="-Xms256m -Xmx512m",
    )
    # Publish on the loopback interface only (security rule: infra ports bind to 127.0.0.1).
    # with_bind_ports() would bind 0.0.0.0; docker-py accepts a (host_ip, host_port) tuple.
    cast(dict[str, Any], container.ports)[f"{port}/tcp"] = ("127.0.0.1", port)
    with container:
        address = f"127.0.0.1:{port}"
        admin = AdminClient({"bootstrap.servers": address})
        _wait_for_broker(admin)
        futures = admin.create_topics(
            [NewTopic(TELEMETRY_TOPIC, num_partitions=3, replication_factor=1)]
        )
        futures[TELEMETRY_TOPIC].result(timeout=30)
        yield address


def _wait_for_broker(admin: AdminClient, timeout_s: float = 90.0) -> None:
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            admin.list_topics(timeout=2)
            return
        except KafkaException:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)


def _consume(address: str, expected: int, timeout_s: float = 30.0) -> list[Any]:
    consumer = Consumer(
        {
            "bootstrap.servers": address,
            "group.id": f"it-{time.monotonic_ns()}",
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
        }
    )
    consumer.subscribe([TELEMETRY_TOPIC])
    records: list[Any] = []
    deadline = time.monotonic() + timeout_s
    try:
        while len(records) < expected and time.monotonic() < deadline:
            message = consumer.poll(1.0)
            if message is None:
                continue
            assert message.error() is None, message.error()
            records.append(message)
        # Nothing beyond the expected count: no duplicate from producer retries.
        extra = consumer.poll(2.0)
        assert extra is None, "more records than the run emitted"
    finally:
        consumer.close()
    return records


def test_a_run_lands_on_the_topic_with_keys_headers_and_valid_bodies(bootstrap: str) -> None:
    scenario = load_scenario(SCENARIO)
    sink = KafkaSink(Producer(producer_config(bootstrap, client_id="it-simulator")))

    async def run() -> int:
        assert await sink.ensure_topic() == 3
        stats = await Simulation(scenario, sink, real_time_factor=0).run(RUN_S)
        return stats.emitted

    assert asyncio.run(run()) == EXPECTED
    assert (sink.delivered, sink.failed) == (EXPECTED, 0)

    records = _consume(bootstrap, EXPECTED)
    assert len(records) == EXPECTED

    reference = InMemorySink()
    asyncio.run(Simulation(scenario, reference, real_time_factor=0).run(RUN_S))
    # Same bytes as the in-memory run: the sink never re-serializes (golden-hash determinism).
    assert sorted((r.key(), r.value()) for r in records) == sorted(
        (key.encode(), value) for key, value in reference.messages
    )

    partition_of: dict[bytes, set[int]] = defaultdict(set)
    sequences: dict[bytes, list[int]] = defaultdict(list)
    for record in sorted(records, key=lambda r: (r.partition(), r.offset())):
        key, value = record.key(), record.value()
        event = json.loads(value)
        MODELS[event["event_type"]].model_validate_json(value)
        assert key.decode() == event["aggregate_id"] == event["payload"]["robot_id"]
        assert dict(record.headers()) == {
            "event_type": event["event_type"].encode(),
            "schema_version": event["schema_version"].encode(),
            "correlation_id": event["correlation_id"].encode(),
        }
        partition_of[key].add(record.partition())
        sequences[key].append(event["payload"]["sequence"])

    assert {key.decode() for key in partition_of} == {r.robot_id for r in scenario.robots}
    assert all(len(partitions) == 1 for partitions in partition_of.values())
    # Per-robot order is kept: one key, one partition, sequences strictly increasing.
    assert all(seq == sorted(seq) and len(set(seq)) == len(seq) for seq in sequences.values())


def test_a_missing_topic_is_reported_before_the_run(bootstrap: str) -> None:
    sink = KafkaSink(
        Producer(producer_config(bootstrap, client_id="it-missing")), topic="robot.nothing.v1"
    )

    async def check() -> None:
        try:
            await sink.ensure_topic(timeout_s=5.0)
        finally:
            await sink.close()

    with pytest.raises(KafkaSinkError, match=r"robot\.nothing\.v1"):
        asyncio.run(check())

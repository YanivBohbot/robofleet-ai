"""The telemetry window reader against a real broker (Testcontainers, needs Docker).

    uv run pytest -m integration -k fleet_agent

Image matches infrastructure/compose (`apache/kafka:4.4.0`, generic DockerContainer as in the
telemetry worker's integration test), published on 127.0.0.1 only. Each test uses its own
topic. Checks the window bounds, the contract validation, and that the reader never creates a
consumer group (so it cannot disturb `telemetry-ingest`).
"""

import asyncio
import json
import socket
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from aiokafka import AIOKafkaProducer
from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from testcontainers.core.container import DockerContainer

from robofleet_fleet_agent.agent.tools.data_sources import TelemetryUnavailableError
from robofleet_fleet_agent.agent.tools.telemetry.kafka_reader import KafkaTelemetryReader

pytestmark = pytest.mark.integration

KAFKA_IMAGE = "apache/kafka:4.4.0"  # keep in step with infrastructure/compose/compose.yaml
ROBOT = "rbt-sim-amr-0002"
EXAMPLE = (
    Path(__file__).resolve().parents[6]
    / "packages/event-contracts/examples/valid/robot.telemetry.received.json"
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture(scope="module")
def bootstrap() -> Iterator[str]:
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
    # with_bind_ports() would bind 0.0.0.0; docker-py accepts a (host_ip, host_port) tuple.
    cast(dict[str, Any], container.ports)[f"{port}/tcp"] = ("127.0.0.1", port)
    with container:
        address = f"127.0.0.1:{port}"
        deadline = time.monotonic() + 90
        while True:
            try:
                asyncio.run(_list_topics(address))
                break
            except Exception:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
        yield address


async def _list_topics(address: str) -> list[str]:
    admin = AIOKafkaAdminClient(bootstrap_servers=address, request_timeout_ms=2000)
    await admin.start()
    try:
        topics: list[str] = await admin.list_topics()
        return topics
    finally:
        await admin.close()


def _telemetry(robot_id: str, battery: float) -> bytes:
    event: dict[str, Any] = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    event["event_id"] = str(uuid.uuid4())
    event["aggregate_id"] = robot_id
    event["payload"]["robot_id"] = robot_id
    event["payload"]["battery"]["percentage"] = battery
    return json.dumps(event).encode()


async def _create_and_fill(address: str, topic: str) -> None:
    admin = AIOKafkaAdminClient(bootstrap_servers=address)
    await admin.start()
    try:
        await admin.create_topics([NewTopic(topic, num_partitions=2, replication_factor=1)])
    finally:
        await admin.close()
    now_ms = int(time.time() * 1000)
    producer = AIOKafkaProducer(bootstrap_servers=address)
    await producer.start()
    try:
        key = ROBOT.encode()
        # Older than the window: must be left out.
        await producer.send_and_wait(
            topic, _telemetry(ROBOT, 99.0), key, timestamp_ms=now_ms - 30 * 60_000
        )
        for offset_s, battery in ((120, 60.0), (60, 59.0), (1, 58.0)):
            await producer.send_and_wait(
                topic, _telemetry(ROBOT, battery), key, timestamp_ms=now_ms - offset_s * 1000
            )
        await producer.send_and_wait(topic, b"{not json", key, timestamp_ms=now_ms)
        other = b"rbt-sim-amr-0001"
        await producer.send_and_wait(
            topic, _telemetry("rbt-sim-amr-0001", 10.0), other, timestamp_ms=now_ms
        )
    finally:
        await producer.stop()


async def _consumer_groups(address: str) -> list[tuple[Any, ...]]:
    admin = AIOKafkaAdminClient(bootstrap_servers=address)
    await admin.start()
    try:
        groups: list[tuple[Any, ...]] = await admin.list_consumer_groups()
        return groups
    finally:
        await admin.close()


def test_the_window_holds_only_recent_valid_samples_of_the_robot(bootstrap: str) -> None:
    topic = f"fleet-agent-test-{uuid.uuid4().hex[:8]}"
    asyncio.run(_create_and_fill(bootstrap, topic))
    reader = KafkaTelemetryReader(bootstrap, topic=topic)
    window = asyncio.run(reader.read_window(ROBOT, 5))
    assert [sample.battery_percentage for sample in window.samples] == [60.0, 59.0, 58.0]
    assert window.invalid_records == 1
    assert window.records_scanned == 5  # 3 samples, 1 invalid, 1 of another robot
    assert window.capped is False
    assert asyncio.run(_consumer_groups(bootstrap)) == []  # no group created, nothing committed


def test_the_record_cap_marks_the_window_partial(bootstrap: str) -> None:
    topic = f"fleet-agent-test-{uuid.uuid4().hex[:8]}"
    asyncio.run(_create_and_fill(bootstrap, topic))
    reader = KafkaTelemetryReader(bootstrap, topic=topic, max_records=2)
    window = asyncio.run(reader.read_window(ROBOT, 5))
    assert window.records_scanned == 2
    assert window.capped is True


def test_a_missing_topic_is_unavailable(bootstrap: str) -> None:
    reader = KafkaTelemetryReader(bootstrap, topic="fleet-agent-test-missing")
    with pytest.raises(TelemetryUnavailableError):
        asyncio.run(reader.read_window(ROBOT, 5))


def test_an_unreachable_broker_is_unavailable() -> None:
    reader = KafkaTelemetryReader(f"127.0.0.1:{_free_port()}", timeout_s=2.0)
    with pytest.raises(TelemetryUnavailableError):
        asyncio.run(reader.read_window(ROBOT, 5))

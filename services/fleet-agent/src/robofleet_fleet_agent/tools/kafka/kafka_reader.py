"""Bounded, read-only window over `robot.telemetry.v1` for one robot (aiokafka).

The data source behind `get_telemetry_trend`. Analytics only: Kafka is never in a control loop
(CLAUDE.md constraint 1), and nothing here produces a message.

- No consumer group (`group_id=None`, partitions assigned by hand) and no commit, so the
  telemetry worker's group `telemetry-ingest` is never touched. Bootstrap 127.0.0.1 (ADR-0013).
- Seeks to "now - N minutes" (`offsets_for_times`), never the topic's start; at most
  `max_records` records and `timeout_s` seconds, a cut window returned as `capped=True`.
- Keys must be the robot id and values valid contract events (ADR-0005); invalid ones are
  counted, heartbeats skipped silently.
- Any failure becomes `TelemetryUnavailableError(<class name>)`, never raw exception text.
- Checked in aiokafka 0.15.0 (`aiokafka/consumer/consumer.py`); `_scan` explains the one private
  call (`client._wait_on_metadata`).
"""

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, Literal, Protocol

from aiokafka import AIOKafkaConsumer, TopicPartition
from pydantic import ValidationError

from robofleet_contracts.events.robot_telemetry_received_v1_schema import RobotTelemetryReceived

TELEMETRY_TOPIC = "robot.telemetry.v1"
TELEMETRY_EVENT_TYPE = "robot.telemetry.received"
CLIENT_ID = "robofleet-fleet-agent-trends"
MAX_RECORDS = 20_000
TIMEOUT_S = 5.0
_BATCH_RECORDS = 1_000
_POLL_MS = 300


@dataclass(frozen=True)
class TelemetrySample:
    timestamp_ms: int  # Kafka record timestamp (producer wall clock), used to order the samples
    battery_percentage: float | None
    temperature_c: float | None
    operational_status: str | None


@dataclass(frozen=True)
class TelemetryWindow:
    samples: list[TelemetrySample]
    records_scanned: int
    invalid_records: int
    capped: bool  # True when a bound (records or time) cut the window short


class TelemetryUnavailableError(Exception):
    """Kafka could not be reached or the topic is missing. Carries the error class only."""


class TelemetrySource(Protocol):
    """What the tool needs. Tests pass a fake; production passes `KafkaTelemetryReader`."""

    async def read_window(self, robot_id: str, minutes: int) -> TelemetryWindow: ...


SKIP: Final = "skip"  # another robot, a heartbeat: not part of this trend
INVALID: Final = "invalid"  # a record that breaks the contract: counted, never shown to the model


def parse_sample(
    robot_id: str, key: bytes | None, value: bytes | None, timestamp_ms: int
) -> TelemetrySample | Literal["skip", "invalid"]:
    """One Kafka record -> a sample of this robot, SKIP or INVALID.

    Pure function, so the validation rules are unit-tested without a broker.
    """
    if key is None or key != robot_id.encode("ascii"):
        return SKIP
    if value is None:
        return INVALID
    try:
        event_type = json.loads(value).get("event_type")
    except (ValueError, AttributeError, RecursionError):  # RecursionError: nested too deeply
        return INVALID
    if event_type != TELEMETRY_EVENT_TYPE:
        return SKIP
    try:
        event = RobotTelemetryReceived.model_validate_json(value)
    except ValidationError:
        return INVALID
    payload = event.payload
    if payload.robot_id.root != robot_id:
        return INVALID
    status = payload.operational_status
    return TelemetrySample(
        timestamp_ms=timestamp_ms,
        battery_percentage=payload.battery.percentage,
        temperature_c=payload.temperature_c,
        operational_status=None if status is None else status.value,
    )


ConsumerFactory = Callable[[str, float], AIOKafkaConsumer]


def default_consumer(bootstrap_servers: str, timeout_s: float) -> AIOKafkaConsumer:
    return AIOKafkaConsumer(
        bootstrap_servers=bootstrap_servers,
        client_id=CLIENT_ID,
        group_id=None,  # no group: never joins `telemetry-ingest`, never commits
        enable_auto_commit=False,
        request_timeout_ms=int(timeout_s * 1000),
    )


class KafkaTelemetryReader:
    def __init__(
        self,
        bootstrap_servers: str,
        *,
        topic: str = TELEMETRY_TOPIC,
        max_records: int = MAX_RECORDS,
        timeout_s: float = TIMEOUT_S,
        clock: Callable[[], float] = time.time,
        consumer_factory: ConsumerFactory = default_consumer,  # tests pass a failing double
    ) -> None:
        self._bootstrap_servers = bootstrap_servers
        self._topic = topic
        self._max_records = max_records
        self._timeout_s = timeout_s
        self._clock = clock
        self._consumer_factory = consumer_factory

    async def read_window(self, robot_id: str, minutes: int) -> TelemetryWindow:
        try:
            return await self._read_window(robot_id, minutes)
        except TelemetryUnavailableError:
            raise
        except Exception as error:
            # KafkaError, OSError, a bug... (not CancelledError: a cancel must still propagate).
            raise TelemetryUnavailableError(type(error).__name__) from None

    async def _read_window(self, robot_id: str, minutes: int) -> TelemetryWindow:
        consumer = self._consumer_factory(self._bootstrap_servers, self._timeout_s)
        collected = _Collected()
        started = False
        try:
            async with asyncio.timeout(self._timeout_s):
                await consumer.start()
                started = True
                await self._scan(consumer, robot_id, minutes, collected)
        except TimeoutError:
            if not started:
                raise TelemetryUnavailableError("TimeoutError") from None
            collected.capped = True  # the window is partial; return what was read
        finally:
            # A failing stop() is mapped by read_window like any other error.
            await consumer.stop()
        return TelemetryWindow(
            samples=sorted(collected.samples, key=lambda sample: sample.timestamp_ms),
            records_scanned=collected.scanned,
            invalid_records=collected.invalid,
            capped=collected.capped,
        )

    async def _scan(
        self, consumer: AIOKafkaConsumer, robot_id: str, minutes: int, out: "_Collected"
    ) -> None:
        # Fast, public existence check: a missing topic is "unavailable" at once, not after a wait.
        if self._topic not in await consumer.topics():
            raise TelemetryUnavailableError("UnknownTopic")
        # `consumer.topics()` fills a throw-away ClusterMetadata (`client.fetch_all_metadata`), so
        # `partitions_for_topic()` would still return None: with no group and nothing assigned yet,
        # the client's own cluster has never loaded this topic. `_wait_on_metadata` loads it into
        # that cluster, which `offsets_for_times`/`end_offsets` also use to find the leaders.
        # Private API, checked in aiokafka 0.15.0 (`aiokafka/client.py`, `_wait_on_metadata`).
        partitions = await consumer._client._wait_on_metadata(self._topic)
        if not partitions:
            raise TelemetryUnavailableError("UnknownTopic")
        assigned = [TopicPartition(self._topic, number) for number in sorted(partitions)]
        consumer.assign(assigned)
        since_ms = int(self._clock() * 1000) - minutes * 60_000
        starts: dict[Any, Any] = await consumer.offsets_for_times(
            {partition: since_ms for partition in assigned}
        )
        ends: dict[Any, int] = await consumer.end_offsets(assigned)
        remaining: dict[TopicPartition, int] = {}
        for partition in assigned:
            found = starts.get(partition)
            if found is not None and found.offset < ends[partition]:
                consumer.seek(partition, found.offset)
                remaining[partition] = ends[partition]
        while remaining:
            batch = await consumer.getmany(
                *remaining.keys(), timeout_ms=_POLL_MS, max_records=_BATCH_RECORDS
            )
            for partition, records in batch.items():
                end = remaining.get(partition)
                if end is None:
                    continue
                for record in records:
                    if record.offset >= end:
                        break
                    if out.scanned >= self._max_records:
                        out.capped = True
                        return
                    out.scanned += 1
                    out.add(parse_sample(robot_id, record.key, record.value, record.timestamp))
                if records and records[-1].offset + 1 >= end:
                    del remaining[partition]


class _Collected:
    """What one scan has gathered so far."""

    def __init__(self) -> None:
        self.samples: list[TelemetrySample] = []
        self.scanned = 0
        self.invalid = 0
        self.capped = False

    def add(self, parsed: TelemetrySample | Literal["skip", "invalid"]) -> None:
        if isinstance(parsed, TelemetrySample):
            self.samples.append(parsed)
        elif parsed == INVALID:
            self.invalid += 1

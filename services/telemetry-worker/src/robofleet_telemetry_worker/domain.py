"""Domain: map a validated telemetry or heartbeat event to a `live:v1` hash update, and to its
`telemetry.samples` history document (`history_document`, Phase 2 step H2). Pure, no I/O.

Encoding rules (data-architecture.md, "Redis key contract live:v1"; read-models/live.v1):
- numbers are decimal strings (never NaN or inf), booleans "true"/"false", timestamps RFC 3339 UTC
  with a `Z`, enums their event value;
- a value the event carries as `null` (faulted sensor, no mission) is unknown: the field is
  DELETED, never written as an empty string;
- a field the event does not carry at all (an optional field left out) is left unchanged. A
  heartbeat carries no pose, so it must not erase the pose the last telemetry wrote.

Every update writes `last_seen_at` (event time) and `updated_at` (worker wall clock). The store
writes `last_sequence` and `last_boot_epoch` itself, from `LiveUpdate.sequence` (payload.sequence,
the per-robot counter shared by telemetry and heartbeats) and `LiveUpdate.boot_epoch`
(payload.boot_epoch, 0 when absent), in the same atomic step as the guard (write only if the pair
(boot_epoch, sequence) is newer, ADR-0018), so the guarded values and the stored ones cannot
diverge.
"""

import hashlib
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from robofleet_contracts.common_v1_schema import ConnectivityState
from robofleet_contracts.events.robot_heartbeat_received_v1_schema import RobotHeartbeatReceived
from robofleet_contracts.events.robot_telemetry_received_v1_schema import RobotTelemetryReceived

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_POSE_FIELDS = ("x_m", "y_m", "yaw_rad")
_MISSION_FIELDS = ("mission_id", "mission_progress_percent")
MAX_BSON_INT64 = 2**63 - 1


class NonFiniteNumberError(ValueError):
    """A number is NaN or infinite. JSON has no such values, so the record is invalid."""


@dataclass(frozen=True)
class LiveUpdate:
    """One hash update: what to set, what to delete, and the guard and ZSET inputs."""

    robot_id: str
    sequence: int
    occurred_at_ms: int  # event time in epoch ms (to spot a producer counter reset)
    set_fields: Mapping[str, str]
    delete_fields: tuple[str, ...] = ()
    # Heartbeats only: score of `live:v1:last_seen` (occurred_at in epoch milliseconds).
    last_seen_score_ms: int | None = None
    # payload.boot_epoch (ADR-0018). 0 for a producer older than schema 1.1, which sends none.
    boot_epoch: int = 0
    event_type: str = field(default="", compare=False)


def event_digest(update: LiveUpdate) -> str:
    """A fixed-length fingerprint of what makes an event unique for its robot: (robot_id,
    boot_epoch, sequence, occurred_at). Stored in the dedupe mark (Phase 2 step H3), so a record
    that reuses an event_id with other content is a collision, never a silent duplicate. 32 hex
    characters (128 bits of SHA-256): a fingerprint, not a secret."""
    identity = f"{update.robot_id}|{update.boot_epoch}|{update.sequence}|{update.occurred_at_ms}"
    return hashlib.sha256(identity.encode("ascii")).hexdigest()[:32]


def format_number(value: float, name: str = "value") -> str:
    """Shortest round-trip decimal (`repr`), which always matches the live.v1 number pattern for
    a finite float: `12.4`, `-3.5`, `1.2e-05`, `1.5e+20`. Integers are written as floats (`42.0`),
    which the pattern also accepts."""
    number = float(value)
    if not math.isfinite(number):
        raise NonFiniteNumberError(f"{name} is not a finite number")
    return repr(number)


def format_timestamp(moment: datetime) -> str:
    """RFC 3339 UTC with millisecond precision and a `Z` (the Timestamp pattern refuses
    `+00:00`). A naive datetime is refused: the worker clock must be timezone-aware."""
    if moment.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def epoch_ms(timestamp: str) -> int:
    """Epoch milliseconds of a validated RFC 3339 UTC timestamp, by integer arithmetic (no float
    rounding). Raises ValueError for a calendar-invalid date the pattern lets through (Feb 30)."""
    try:
        moment = datetime.fromisoformat(timestamp)
    except ValueError as error:
        # Never quote the parser's text: it repeats the untrusted value (it goes to the DLQ header).
        raise ValueError("occurred_at is not a valid date") from error
    return (moment.astimezone(UTC) - _EPOCH) // timedelta(milliseconds=1)


def _boot_epoch(value: int | None) -> int:
    """An event without a boot epoch (schema 1.0 producer) compares as epoch 0."""
    return 0 if value is None else value


def _common(occurred_at: str, now: datetime) -> dict[str, str]:
    return {"last_seen_at": occurred_at, "updated_at": format_timestamp(now)}


def from_telemetry(event: RobotTelemetryReceived, now: datetime) -> LiveUpdate:
    payload = event.payload
    present = payload.model_fields_set
    set_fields: dict[str, str] = {}
    delete: list[str] = []

    if payload.pose is None:
        delete.extend(_POSE_FIELDS)
    else:
        for name in _POSE_FIELDS:
            set_fields[name] = format_number(getattr(payload.pose, name), name)

    if payload.battery.percentage is None:
        delete.append("battery_percentage")
    else:
        set_fields["battery_percentage"] = format_number(
            payload.battery.percentage, "battery_percentage"
        )
    set_fields["charging"] = "true" if payload.battery.charging else "false"

    if payload.temperature_c is None:
        delete.append("temperature_c")
    else:
        set_fields["temperature_c"] = format_number(payload.temperature_c, "temperature_c")

    if "operational_status" in present:
        if payload.operational_status is None:
            delete.append("operational_status")
        else:
            set_fields["operational_status"] = payload.operational_status.value

    if "mission" in present:
        if payload.mission is None:
            delete.extend(_MISSION_FIELDS)
        else:
            set_fields["mission_id"] = payload.mission.mission_id.root
            set_fields["mission_progress_percent"] = format_number(
                payload.mission.progress_percent, "mission_progress_percent"
            )

    # Note: payload.connectivity is link quality, not the live `connectivity` state. Liveness
    # (connectivity, last_seen ZSET) follows heartbeats only (phase-1-plan.md, P1-10).
    occurred_at_ms = epoch_ms(event.occurred_at.root)  # rejects calendar-invalid dates
    set_fields.update(_common(event.occurred_at.root, now))
    return LiveUpdate(
        robot_id=payload.robot_id.root,
        sequence=payload.sequence,
        occurred_at_ms=occurred_at_ms,
        set_fields=set_fields,
        delete_fields=tuple(delete),
        boot_epoch=_boot_epoch(payload.boot_epoch),
        event_type=event.event_type,
    )


HistoryDocument = dict[str, Any]


def _parse_occurred_at(timestamp: str) -> datetime:
    try:
        moment = datetime.fromisoformat(timestamp)
    except ValueError as error:
        # Never quote the parser's text: it repeats the untrusted value (it goes to the DLQ header).
        raise ValueError("occurred_at is not a valid date") from error
    return moment.astimezone(UTC)


def _finite(value: Any, name: str) -> None:
    """Raise NonFiniteNumberError for a NaN or infinite float anywhere inside `value`."""
    if isinstance(value, float) and not math.isfinite(value):
        raise NonFiniteNumberError(f"{name} is not a finite number")
    if isinstance(value, dict):
        for key, item in value.items():
            _finite(item, f"{name}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _finite(item, f"{name}[{index}]")


def _telemetry_measurements(event: RobotTelemetryReceived) -> HistoryDocument:
    """The payload's measurements as top-level fields with fixed names (`null` = unknown). The
    arrays keep their items as sub-documents, dumped in JSON mode (enums as their value)."""
    payload = event.payload
    pose, velocity, mission = payload.pose, payload.velocity, payload.mission
    return {
        "x_m": None if pose is None else pose.x_m,
        "y_m": None if pose is None else pose.y_m,
        "yaw_rad": None if pose is None else pose.yaw_rad,
        "linear_x_mps": None if velocity is None else velocity.linear_x_mps,
        "angular_z_radps": None if velocity is None else velocity.angular_z_radps,
        "acceleration_mps2": payload.acceleration_mps2,
        "battery_percentage": payload.battery.percentage,
        "charging": payload.battery.charging,
        "battery_voltage_v": payload.battery.voltage_v,
        "temperature_c": payload.temperature_c,
        "cpu_percent": payload.system.cpu_percent,
        "memory_percent": payload.system.memory_percent,
        "network_latency_ms": payload.system.network_latency_ms,
        "link_quality_percent": payload.connectivity.link_quality_percent,
        "transport": (
            None if payload.connectivity.transport is None else payload.connectivity.transport.value
        ),
        "operational_status": (
            None if payload.operational_status is None else payload.operational_status.value
        ),
        "mission_id": None if mission is None else mission.mission_id.root,
        "mission_progress_percent": None if mission is None else mission.progress_percent,
        "motors": (
            None
            if payload.motors is None
            else [motor.model_dump(mode="json") for motor in payload.motors]
        ),
        "joint_states": (
            None
            if payload.joint_states is None
            else [joint.model_dump(mode="json") for joint in payload.joint_states]
        ),
        "error_codes": [code.root for code in payload.error_codes],
        "sensor_faults": list(payload.sensor_faults),
    }


def history_document(
    event: RobotTelemetryReceived | RobotHeartbeatReceived, ingested_at: datetime
) -> HistoryDocument:
    """The `telemetry.samples` document of one validated event (Phase 2 step H2).

    Shape: `{ ingested_at, occurred_at, event_id, event_type, meta: { robot_id, schema_version },
    sequence, boot_epoch, ...measurements }`. `ingested_at` is the time-series time field (the
    worker's clock, D3); `occurred_at` is a BSON date too, so the `{ meta.robot_id, occurred_at }`
    index can serve a robot's history by event time. Every key is a fixed name, never one read
    from the untrusted payload. A heartbeat carries no measurements: its document only marks that
    the robot was heard, so a gap in the history stays visible.

    Raises ValueError (the record is then invalid) for a naive clock, a calendar-invalid date, a
    sequence beyond a BSON int64, or a NaN or infinite number anywhere in the document.
    """
    if ingested_at.tzinfo is None:
        raise ValueError("ingested_at must be timezone-aware")
    payload = event.payload
    if payload.sequence > MAX_BSON_INT64:
        raise ValueError("sequence does not fit in a BSON 64-bit integer")
    document: HistoryDocument = {
        "ingested_at": ingested_at.astimezone(UTC),
        "occurred_at": _parse_occurred_at(event.occurred_at.root),
        "event_id": event.event_id.root,
        "event_type": event.event_type,
        "meta": {"robot_id": payload.robot_id.root, "schema_version": event.schema_version},
        "sequence": payload.sequence,
        "boot_epoch": _boot_epoch(payload.boot_epoch),
    }
    if isinstance(event, RobotTelemetryReceived):
        document.update(_telemetry_measurements(event))
    for name, value in document.items():
        _finite(value, name)
    return document


def from_heartbeat(event: RobotHeartbeatReceived, now: datetime) -> LiveUpdate:
    payload = event.payload
    set_fields: dict[str, str] = {"connectivity": ConnectivityState.ONLINE.value}
    delete: list[str] = []
    if "operational_status" in payload.model_fields_set:
        if payload.operational_status is None:
            delete.append("operational_status")
        else:
            set_fields["operational_status"] = payload.operational_status.value
    occurred_at_ms = epoch_ms(event.occurred_at.root)  # rejects calendar-invalid dates
    set_fields.update(_common(event.occurred_at.root, now))
    return LiveUpdate(
        robot_id=payload.robot_id.root,
        sequence=payload.sequence,
        occurred_at_ms=occurred_at_ms,
        set_fields=set_fields,
        delete_fields=tuple(delete),
        last_seen_score_ms=occurred_at_ms,
        boot_epoch=_boot_epoch(payload.boot_epoch),
        event_type=event.event_type,
    )

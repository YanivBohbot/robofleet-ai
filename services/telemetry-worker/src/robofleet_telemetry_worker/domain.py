"""Domain: map a validated telemetry or heartbeat event to a `live:v1` hash update. Pure, no I/O.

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

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from robofleet_contracts.common_v1_schema import ConnectivityState
from robofleet_contracts.events.robot_heartbeat_received_v1_schema import RobotHeartbeatReceived
from robofleet_contracts.events.robot_telemetry_received_v1_schema import RobotTelemetryReceived

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_POSE_FIELDS = ("x_m", "y_m", "yaw_rad")
_MISSION_FIELDS = ("mission_id", "mission_progress_percent")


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
        raise ValueError(f"occurred_at is not a valid date: {error}") from error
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

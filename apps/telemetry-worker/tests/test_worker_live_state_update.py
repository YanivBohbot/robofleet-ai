"""Domain mapping: a validated event -> the live:v1 hash update (pure, no I/O)."""

import json
import math
import re
from datetime import UTC, datetime
from typing import Any

import pytest
from worker_fakes import EXAMPLES, heartbeat_event, telemetry_event

from robofleet_contracts.events.robot_heartbeat_received_v1_schema import RobotHeartbeatReceived
from robofleet_contracts.events.robot_telemetry_received_v1_schema import RobotTelemetryReceived
from robofleet_telemetry_worker.live_state_update import (
    NonFiniteNumberError,
    event_digest,
    format_number,
    format_timestamp,
    from_heartbeat,
    from_telemetry,
    history_document,
)

# The live.v1 number pattern (read-models/live.v1.schema.json).
NUMBER = re.compile(r"^-?(0|[1-9][0-9]*)([.][0-9]+)?([eE][-+]?[0-9]+)?$")
TIMESTAMP = re.compile(
    r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]"
    r"([.][0-9]{1,6})?Z$"
)
NOW = datetime(2026, 12, 6, 11, 30, 0, 262000, tzinfo=UTC)
# 2026-12-06T11:30:00.250Z, the fixtures' occurred_at, in epoch milliseconds.
OCCURRED_MS = int(datetime(2026, 12, 6, 11, 30, 0, tzinfo=UTC).timestamp()) * 1000 + 250


def _telemetry(drop: tuple[str, ...] = (), **payload: Any) -> RobotTelemetryReceived:
    return RobotTelemetryReceived.model_validate_json(telemetry_event(drop=drop, **payload))


def _heartbeat(drop: tuple[str, ...] = (), **payload: Any) -> RobotHeartbeatReceived:
    return RobotHeartbeatReceived.model_validate_json(heartbeat_event(drop=drop, **payload))


def test_telemetry_fixture_maps_every_live_field() -> None:
    raw = (EXAMPLES / "valid" / "robot.telemetry.received.json").read_bytes()
    update = from_telemetry(RobotTelemetryReceived.model_validate_json(raw), NOW)

    assert update.robot_id == "rbt-wh1-003"
    assert update.sequence == 1842
    assert update.set_fields == {
        "x_m": "12.4",
        "y_m": "3.75",
        "yaw_rad": "1.5708",
        "battery_percentage": "76.5",
        "charging": "false",
        "temperature_c": "41.2",
        "operational_status": "EXECUTING_MISSION",
        "mission_id": "0193a7c4-2222-7b3a-9c4d-5e6f7a8b9c0d",
        "mission_progress_percent": "42.0",
        "last_seen_at": "2026-12-06T11:30:00.250Z",
        "updated_at": "2026-12-06T11:30:00.262Z",
    }
    # last_sequence is written by the store from update.sequence, inside the guard (one value).
    assert "last_sequence" not in update.set_fields
    assert update.occurred_at_ms == OCCURRED_MS
    assert update.delete_fields == ()
    # Telemetry never touches liveness: connectivity and the last_seen ZSET follow heartbeats.
    assert "connectivity" not in update.set_fields
    assert update.last_seen_score_ms is None


def test_faulted_sensors_are_deleted_not_written_empty() -> None:
    raw = (EXAMPLES / "valid" / "robot.telemetry.received--sensor-faults.json").read_bytes()
    update = from_telemetry(RobotTelemetryReceived.model_validate_json(raw), NOW)

    assert "temperature_c" in update.delete_fields
    assert "temperature_c" not in update.set_fields
    assert all(value != "" for value in update.set_fields.values())


def test_null_pose_and_battery_percentage_delete_their_fields() -> None:
    battery = {"percentage": None, "charging": True, "voltage_v": None}
    update = from_telemetry(_telemetry(pose=None, battery=battery), NOW)

    assert set(update.delete_fields) >= {"x_m", "y_m", "yaw_rad", "battery_percentage"}
    assert update.set_fields["charging"] == "true"


def test_null_mission_deletes_both_mission_fields() -> None:
    update = from_telemetry(_telemetry(mission=None), NOW)

    assert set(update.delete_fields) >= {"mission_id", "mission_progress_percent"}
    assert "mission_id" not in update.set_fields


def test_fields_the_event_does_not_carry_are_left_unchanged() -> None:
    # operational_status and mission are optional: absent means "not reported", not "unknown".
    update = from_telemetry(_telemetry(drop=("operational_status", "mission")), NOW)

    touched = set(update.set_fields) | set(update.delete_fields)
    assert "operational_status" not in touched
    assert "mission_id" not in touched
    assert "mission_progress_percent" not in touched


def test_heartbeat_marks_online_and_scores_last_seen_in_epoch_ms() -> None:
    raw = (EXAMPLES / "valid" / "robot.heartbeat.received.json").read_bytes()
    update = from_heartbeat(RobotHeartbeatReceived.model_validate_json(raw), NOW)

    assert update.set_fields == {
        "connectivity": "ONLINE",
        "operational_status": "EXECUTING_MISSION",
        "last_seen_at": "2026-12-06T11:30:00.250Z",
        "updated_at": "2026-12-06T11:30:00.262Z",
    }
    assert update.sequence == 601
    assert update.delete_fields == ()
    assert update.last_seen_score_ms == OCCURRED_MS
    assert update.occurred_at_ms == OCCURRED_MS


def test_heartbeat_without_status_leaves_status_unchanged() -> None:
    update = from_heartbeat(_heartbeat(drop=("operational_status",)), NOW)

    assert "operational_status" not in update.set_fields
    assert "operational_status" not in update.delete_fields


def test_heartbeat_with_a_calendar_invalid_date_is_rejected() -> None:
    # The Timestamp pattern lets Feb 30 through; the epoch-ms conversion must not.
    event = _heartbeat()
    event.occurred_at.root = "2026-02-30T00:00:00Z"
    with pytest.raises(ValueError, match="occurred_at"):
        from_heartbeat(event, NOW)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (12.4, "12.4"),
        (0.0, "0.0"),
        (-3.5, "-3.5"),
        (1.2e-05, "1.2e-05"),
        (1.5e20, "1.5e+20"),
        (1e16, "1e+16"),
        (42, "42.0"),
        (5e-324, "5e-324"),
    ],
)
def test_format_number_matches_the_live_pattern(value: float, expected: str) -> None:
    text = format_number(value)
    assert text == expected
    assert NUMBER.fullmatch(text)
    assert float(text) == value


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_format_number_refuses_non_finite_values(value: float) -> None:
    with pytest.raises(NonFiniteNumberError):
        format_number(value)


def test_non_finite_sensor_value_from_json_is_refused() -> None:
    # Pydantic accepts NaN/Infinity tokens from JSON by default; the mapping must catch them.
    raw = telemetry_event().replace(b'"temperature_c":41.2', b'"temperature_c":NaN')
    event = RobotTelemetryReceived.model_validate_json(raw)
    assert math.isnan(event.payload.temperature_c or 0.0)
    with pytest.raises(NonFiniteNumberError, match="temperature_c"):
        from_telemetry(event, NOW)


@pytest.mark.parametrize(
    "now",
    [
        NOW,
        datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        datetime(2026, 1, 2, 3, 4, 5, 1, tzinfo=UTC),
    ],
)
def test_format_timestamp_is_rfc3339_utc_with_z(now: datetime) -> None:
    text = format_timestamp(now)
    assert TIMESTAMP.fullmatch(text), text
    assert text.endswith("Z")
    assert "+00:00" not in text


def test_format_timestamp_converts_other_offsets_to_utc() -> None:
    from datetime import timedelta, timezone

    local = datetime(2026, 1, 2, 5, 4, 5, tzinfo=timezone(timedelta(hours=2)))
    assert format_timestamp(local) == "2026-01-02T03:04:05.000Z"


def test_fixture_helper_builds_the_canonical_fixture() -> None:
    # Guard for the helper the other tests rely on.
    assert json.loads(telemetry_event())["payload"]["sequence"] == 1842


# --- producer boot epoch (ADR-0018) ------------------------------------------------------------


def test_telemetry_and_heartbeat_carry_the_producer_boot_epoch() -> None:
    epoch = 1_796_981_400_000
    assert from_telemetry(_telemetry(boot_epoch=epoch), NOW).boot_epoch == epoch
    assert from_heartbeat(_heartbeat(boot_epoch=epoch), NOW).boot_epoch == epoch


def test_an_event_without_a_boot_epoch_is_epoch_zero() -> None:
    # Producers older than schema 1.1 send none: they compare as epoch 0.
    assert from_telemetry(_telemetry(), NOW).boot_epoch == 0
    assert from_heartbeat(_heartbeat(), NOW).boot_epoch == 0


def test_the_boot_epoch_is_never_a_hash_field_of_the_update() -> None:
    # The store writes last_boot_epoch itself, from update.boot_epoch, inside the guard.
    update = from_telemetry(_telemetry(boot_epoch=7), NOW)
    assert "last_boot_epoch" not in update.set_fields
    assert "boot_epoch" not in update.set_fields


# --- history document (telemetry.samples, Phase 2 step H2) ---------------------------------------

INGESTED = datetime(2026, 12, 17, 9, 0, 0, 123000, tzinfo=UTC)
OCCURRED = datetime(2026, 12, 6, 11, 30, 0, 250000, tzinfo=UTC)


def test_telemetry_history_document_has_the_envelope_meta_and_flattened_measurements() -> None:
    fixture_id = {"event_id": "0193a7c4-0001-7000-8000-000000000001"}
    event = RobotTelemetryReceived.model_validate_json(
        telemetry_event(envelope=fixture_id, boot_epoch=1_796_981_400_000)
    )
    document = history_document(event, INGESTED)

    assert document["ingested_at"] == INGESTED
    assert document["occurred_at"] == OCCURRED  # a BSON date, so the index on it works
    assert document["event_id"] == "0193a7c4-0001-7000-8000-000000000001"
    assert document["event_type"] == "robot.telemetry.received"
    # No site_id: neither the envelope nor the payload carries one (a deviation from the plan).
    assert document["meta"] == {"robot_id": "rbt-wh1-003", "schema_version": "1.0"}
    assert (document["sequence"], document["boot_epoch"]) == (1842, 1_796_981_400_000)
    assert (document["x_m"], document["y_m"], document["yaw_rad"]) == (12.4, 3.75, 1.5708)
    assert (document["linear_x_mps"], document["angular_z_radps"]) == (0.8, 0.05)
    assert document["acceleration_mps2"] == 0.1
    assert (document["battery_percentage"], document["charging"]) == (76.5, False)
    assert document["battery_voltage_v"] == 25.1
    assert document["temperature_c"] == 41.2
    assert (document["cpu_percent"], document["memory_percent"]) == (34.0, 51.2)
    assert document["network_latency_ms"] == 18.0
    assert (document["link_quality_percent"], document["transport"]) == (92.0, "simulated")
    assert document["operational_status"] == "EXECUTING_MISSION"
    assert document["mission_id"] == "0193a7c4-2222-7b3a-9c4d-5e6f7a8b9c0d"
    assert document["mission_progress_percent"] == 42.0
    assert document["motors"] == [
        {"motor_id": "wheel_left", "status": "OK", "temperature_c": 38.0, "current_a": 2.1},
        {"motor_id": "wheel_right", "status": "OK", "temperature_c": 38.4, "current_a": 2.2},
    ]
    assert document["joint_states"] == []
    assert document["error_codes"] == []
    assert document["sensor_faults"] == []
    # Only fixed names, never a key taken from the untrusted payload.
    assert all(re.fullmatch(r"[a-z_0-9]+", key) for key in document)


def test_unknown_values_are_stored_as_null_and_a_missing_boot_epoch_as_zero() -> None:
    document = history_document(
        _telemetry(pose=None, velocity=None, temperature_c=None, mission=None), INGESTED
    )

    assert document["boot_epoch"] == 0
    for name in ("x_m", "y_m", "yaw_rad", "linear_x_mps", "angular_z_radps", "temperature_c"):
        assert document[name] is None
    assert document["mission_id"] is None
    assert document["mission_progress_percent"] is None


def test_heartbeat_history_document_has_no_measurements() -> None:
    document = history_document(_heartbeat(), INGESTED)

    assert set(document) == {
        "ingested_at",
        "occurred_at",
        "event_id",
        "event_type",
        "meta",
        "sequence",
        "boot_epoch",
    }
    assert document["event_type"] == "robot.heartbeat.received"
    assert document["sequence"] == 601


def test_history_document_refuses_a_naive_clock() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        history_document(_heartbeat(), datetime(2026, 12, 17, 9, 0, 0))


def test_history_document_refuses_a_sequence_beyond_a_bson_int64() -> None:
    # The live state compares decimal strings, but BSON has no integer above 2^63 - 1: the whole
    # insert_many would fail on the client. The record is invalid instead.
    with pytest.raises(ValueError, match="sequence"):
        history_document(_heartbeat(sequence=2**63), INGESTED)


def test_history_document_refuses_a_non_finite_number_outside_the_live_fields() -> None:
    event = _telemetry()
    event.payload.system.cpu_percent = math.nan
    with pytest.raises(NonFiniteNumberError, match="cpu_percent"):
        history_document(event, INGESTED)


def test_the_event_digest_is_fixed_length_and_changes_with_the_identity_fields() -> None:
    base = from_telemetry(_telemetry(boot_epoch=5, sequence=10), INGESTED)
    digest = event_digest(base)
    assert len(digest) == 32
    assert all(c in "0123456789abcdef" for c in digest)
    assert event_digest(from_telemetry(_telemetry(boot_epoch=5, sequence=10), INGESTED)) == digest
    for other in (
        _telemetry(boot_epoch=5, sequence=11),
        _telemetry(boot_epoch=6, sequence=10),
        _telemetry(boot_epoch=5, sequence=10, robot_id="rbt-wh1-004"),
    ):
        assert event_digest(from_telemetry(other, INGESTED)) != digest
    later = RobotTelemetryReceived.model_validate_json(
        telemetry_event(boot_epoch=5, sequence=10, envelope={"occurred_at": "2026-12-06T12:00:00Z"})
    )
    assert event_digest(from_telemetry(later, INGESTED)) != digest

"""Engine tests: determinism (E4 / ADR-0009), contract conformance and failure injection."""

import asyncio
import itertools
import json
from collections import defaultdict
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from pydantic import BaseModel
from referencing import Registry, Resource

from robofleet_contracts.events.robot_heartbeat_received_v1_schema import RobotHeartbeatReceived
from robofleet_contracts.events.robot_telemetry_received_v1_schema import RobotTelemetryReceived
from robofleet_simulator.engine import Simulation, run_correlation_id
from robofleet_simulator.ids import unix_ms
from robofleet_simulator.scenario import Scenario, load_scenario
from robofleet_simulator.sinks import InMemorySink

ROOT = Path(__file__).resolve().parents[3]
SCENARIO = ROOT / "robotics" / "python-simulator" / "scenarios" / "warehouse-1.yaml"
SCHEMAS = ROOT / "packages" / "event-contracts" / "schemas"

# Golden run: warehouse-1, seed 42, 180 simulated seconds. Changing a model on purpose means
# updating this hash in the same PR, with the reason in the PR description (testing strategy).
GOLDEN_DURATION_S = 180.0
GOLDEN_SHA256 = "defc091b4c233ea9194a09cda0b0de571d8eb72848d866390f5924b83f357075"
GOLDEN_EMITTED = 2610

Event = dict[str, Any]


def _run(scenario: Scenario, duration_s: float) -> InMemorySink:
    sink = InMemorySink()
    asyncio.run(Simulation(scenario, sink, real_time_factor=0).run(duration_s))
    return sink


@cache
def _golden() -> InMemorySink:
    return _run(load_scenario(SCENARIO), GOLDEN_DURATION_S)


def _events(sink: InMemorySink) -> list[Event]:
    return [json.loads(value) for _, value in sink.messages]


def _t_ms(event: Event) -> int:
    """Sim time of an event, in ms since the scenario epoch."""
    occurred = datetime.fromisoformat(event["occurred_at"])
    epoch = load_scenario(SCENARIO).epoch
    return unix_ms(occurred) - unix_ms(epoch)


@cache
def _validators() -> dict[str, Draft202012Validator]:
    docs = [
        json.loads(p.read_text(encoding="utf-8"))
        for p in [*SCHEMAS.glob("*.json"), *SCHEMAS.glob("events/*.json")]
    ]
    registry: Registry[Any] = Registry().with_resources(
        (d["$id"], Resource.from_contents(d)) for d in docs
    )
    return {
        d["properties"]["event_type"]["const"]: Draft202012Validator(d, registry=registry)
        for d in docs
        if "const" in d.get("properties", {}).get("event_type", {})
    }


def test_same_seed_gives_byte_identical_events() -> None:
    first = _run(load_scenario(SCENARIO), 30.0)
    second = _run(load_scenario(SCENARIO), 30.0)
    assert first.messages == second.messages
    assert first.closed


def test_another_seed_gives_different_events() -> None:
    scenario = load_scenario(SCENARIO)
    other = scenario.model_copy(update={"seed": scenario.seed + 1})
    assert _run(scenario, 10.0).digest() != _run(other, 10.0).digest()


def test_golden_run_matches_recorded_hash() -> None:
    sink = _golden()
    assert len(sink.messages) == GOLDEN_EMITTED
    assert sink.digest() == GOLDEN_SHA256


def test_every_event_matches_the_contracts() -> None:
    models: dict[str, type[BaseModel]] = {
        "robot.telemetry.received": RobotTelemetryReceived,
        "robot.heartbeat.received": RobotHeartbeatReceived,
    }
    validators = _validators()
    for key, value in _golden().messages:
        event = json.loads(value)
        errors = [e.message for e in validators[event["event_type"]].iter_errors(event)]
        assert errors == [], (event["event_type"], errors)
        models[event["event_type"]].model_validate_json(value)
        assert key == event["payload"]["robot_id"] == event["aggregate_id"]


def test_event_ids_are_unique_uuid7_carrying_occurred_at() -> None:
    events = _events(_golden())
    ids = [e["event_id"] for e in events]
    assert len(set(ids)) == len(ids)
    for event in events:
        hex_id = event["event_id"].replace("-", "")
        assert hex_id[12] == "7"
        assert int(hex_id[:12], 16) == unix_ms(datetime.fromisoformat(event["occurred_at"]))


def test_rates_match_the_scenario() -> None:
    counts: dict[tuple[str, str], int] = defaultdict(int)
    for event in _events(_golden()):
        counts[(event["aggregate_id"], event["event_type"])] += 1
    # 180 s at 2 Hz telemetry and 1 Hz heartbeat; robot 3 loses a 30 s network drop.
    assert counts[("rbt-sim-amr-0001", "robot.telemetry.received")] == 360
    assert counts[("rbt-sim-amr-0001", "robot.heartbeat.received")] == 180
    assert counts[("rbt-sim-amr-0003", "robot.telemetry.received")] == 300
    assert counts[("rbt-sim-amr-0003", "robot.heartbeat.received")] == 150


def test_one_sequence_per_robot_with_a_gap_only_during_the_network_drop() -> None:
    by_robot: dict[str, list[Event]] = defaultdict(list)
    for event in _events(_golden()):
        by_robot[event["aggregate_id"]].append(event)
    for robot_id, events in by_robot.items():
        sequences = [e["payload"]["sequence"] for e in events]
        assert sequences[0] == 0
        steps = [b - a for a, b in itertools.pairwise(sequences)]
        if robot_id != "rbt-sim-amr-0003":
            assert set(steps) == {1}, robot_id
        else:
            # 30 s lost at 3 events/s: one jump of 90 + 1, everything else consecutive.
            assert sorted(set(steps)) == [1, 91]
            assert steps.count(91) == 1


def test_network_drop_window_is_exact() -> None:
    times = [_t_ms(e) for e in _events(_golden()) if e["aggregate_id"] == "rbt-sim-amr-0003"]
    assert not [t for t in times if 60_000 <= t < 90_000]
    assert max(t for t in times if t < 60_000) == 59_500
    assert min(t for t in times if t >= 60_000) == 90_000


def test_sensor_fault_nulls_the_value_and_names_the_sensor() -> None:
    telemetry = [
        e
        for e in _events(_golden())
        if e["aggregate_id"] == "rbt-sim-amr-0002" and e["event_type"] == "robot.telemetry.received"
    ]
    for event in telemetry:
        faulted = 120_000 <= _t_ms(event) < 165_000
        payload = event["payload"]
        assert (payload["temperature_c"] is None) is faulted
        assert payload["sensor_faults"] == (["temperature"] if faulted else [])


def test_robots_move_and_stay_on_the_map() -> None:
    scenario = load_scenario(SCENARIO)
    poses = [
        e["payload"]["pose"]
        for e in _events(_golden())
        if e["event_type"] == "robot.telemetry.received"
    ]
    assert all(
        0 <= p["x_m"] <= scenario.map.width_m and 0 <= p["y_m"] <= scenario.map.height_m
        for p in poses
    )
    assert len({(p["x_m"], p["y_m"]) for p in poses}) > 100


@pytest.mark.parametrize("duration_s", [0.0, 0.04])
def test_runs_shorter_than_one_period_emit_nothing(duration_s: float) -> None:
    assert _run(load_scenario(SCENARIO), duration_s).messages == []


def test_run_correlation_id_is_the_one_every_event_carries() -> None:
    # Used before the run (registration requests, logs), so it must match the events exactly.
    scenario = load_scenario(SCENARIO)
    assert {e["correlation_id"] for e in _events(_golden())} == {run_correlation_id(scenario)}

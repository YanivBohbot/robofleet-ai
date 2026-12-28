"""Engine tests: determinism (E4 / ADR-0009), contract conformance and failure injection."""

import asyncio
import itertools
import json
from collections import defaultdict
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from jsonschema import Draft202012Validator
from pydantic import BaseModel
from referencing import Registry, Resource

from robofleet_contracts.events.robot_heartbeat_received_v1_schema import RobotHeartbeatReceived
from robofleet_contracts.events.robot_telemetry_received_v1_schema import RobotTelemetryReceived
from robofleet_simulator.engine import Simulation, run_correlation_id
from robofleet_simulator.ids import unix_ms
from robofleet_simulator.robot import Mode
from robofleet_simulator.scenario import Scenario, load_scenario
from robofleet_simulator.sinks import InMemorySink

ROOT = Path(__file__).resolve().parents[3]
SCENARIO = ROOT / "robotics" / "python-simulator" / "scenarios" / "warehouse-1.yaml"
SCHEMAS = ROOT / "packages" / "event-contracts" / "schemas"

# Golden run: warehouse-1, seed 42, 180 simulated seconds. Changing a model on purpose means
# updating this hash in the same PR, with the reason in the PR description (testing strategy).
# 2026-12-14 (ADR-0018): schema_version "1.0" -> "1.1" is the only byte change (the golden run
# injects no boot epoch); with the constant set back to "1.0" the run gives the previous hash
# defc091b4c233ea9194a09cda0b0de571d8eb72848d866390f5924b83f357075.
GOLDEN_DURATION_S = 180.0
GOLDEN_SHA256 = "489942f88fd29cd4dd800a3a4960516dbac343ead0d31a54056c9e3590226358"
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
    _assert_matches_the_contracts(_golden())


def _assert_matches_the_contracts(sink: InMemorySink) -> None:
    models: dict[str, type[BaseModel]] = {
        "robot.telemetry.received": RobotTelemetryReceived,
        "robot.heartbeat.received": RobotHeartbeatReceived,
    }
    validators = _validators()
    for key, value in sink.messages:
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


# --- producer boot epoch (ADR-0018) ------------------------------------------------------------

BOOT_EPOCH = 1_796_981_400_000


def test_every_event_carries_the_injected_boot_epoch() -> None:
    sink = InMemorySink()
    simulation = Simulation(
        load_scenario(SCENARIO), sink, real_time_factor=0, boot_epoch=BOOT_EPOCH
    )
    asyncio.run(simulation.run(5.0))
    events = _events(sink)
    assert {e["event_type"] for e in events} == {
        "robot.telemetry.received",
        "robot.heartbeat.received",
    }
    assert {e["payload"]["boot_epoch"] for e in events} == {BOOT_EPOCH}
    assert {e["schema_version"] for e in events} == {"1.1"}
    validators = _validators()
    for event in events:
        assert list(validators[event["event_type"]].iter_errors(event)) == []


def _run_with_epoch(boot_epoch: int, duration_s: float = 5.0) -> list[Event]:
    sink = InMemorySink()
    scenario = load_scenario(SCENARIO)
    simulation = Simulation(scenario, sink, real_time_factor=0, boot_epoch=boot_epoch)
    asyncio.run(simulation.run(duration_s))
    return _events(sink)


def test_the_boot_epoch_changes_only_the_event_ids_in_a_run() -> None:
    plain = _events(_run(load_scenario(SCENARIO), 5.0))
    with_epoch = _run_with_epoch(7)
    for event in itertools.chain(plain, with_epoch):
        event.pop("event_id")
    for event in with_epoch:
        assert event["payload"].pop("boot_epoch") == 7
    assert with_epoch == plain  # same sequences (from 0), times and values (physics untouched)


def test_the_same_boot_epoch_gives_the_same_event_ids() -> None:
    first = [e["event_id"] for e in _run_with_epoch(BOOT_EPOCH)]
    assert first == [e["event_id"] for e in _run_with_epoch(BOOT_EPOCH)]


@pytest.mark.parametrize(
    ("epoch_a", "epoch_b"),
    [(BOOT_EPOCH, BOOT_EPOCH + 100_000), (0, 1), (2**32, 2**32 + 1), (5, 2**32 + 5)],
)
def test_a_restarted_producer_reuses_no_event_id(epoch_a: int, epoch_b: int) -> None:
    # The coming event_id dedupe would drop a restarted run's events if ids repeated (ADR-0018:
    # the scenario epoch is fixed, so occurred_at, and the uuid7 time field, repeat).
    ids_a = {e["event_id"] for e in _run_with_epoch(epoch_a)}
    ids_b = {e["event_id"] for e in _run_with_epoch(epoch_b)}
    assert ids_a.isdisjoint(ids_b)


@pytest.mark.parametrize("boot_epoch", [0, BOOT_EPOCH])
def test_a_boot_epoch_run_reuses_no_event_id_of_a_run_without_one(boot_epoch: int) -> None:
    plain = {e["event_id"] for e in _events(_run(load_scenario(SCENARIO), 5.0))}
    assert plain.isdisjoint(e["event_id"] for e in _run_with_epoch(boot_epoch))


def test_boot_epoch_event_ids_stay_uuid7_carrying_occurred_at() -> None:
    for event in _run_with_epoch(BOOT_EPOCH):
        hex_id = event["event_id"].replace("-", "")
        assert hex_id[12] == "7"
        assert int(hex_id[:12], 16) == unix_ms(datetime.fromisoformat(event["occurred_at"]))


def test_without_an_injected_boot_epoch_the_field_is_left_out() -> None:
    # The deterministic default (stdout runs, golden hash): no wall clock, no boot epoch.
    events = _events(_run(load_scenario(SCENARIO), 2.0))
    assert events
    assert all("boot_epoch" not in e["payload"] for e in events)
    assert {e["schema_version"] for e in events} == {"1.1"}


@pytest.mark.parametrize("boot_epoch", [-1, 2**53])
def test_a_boot_epoch_outside_the_contract_is_refused(boot_epoch: int) -> None:
    with pytest.raises(ValueError, match="boot_epoch"):
        Simulation(load_scenario(SCENARIO), InMemorySink(), boot_epoch=boot_epoch)


# --- missions and emergency stop ----------------------------------------------------------------

MISSION_ID = UUID("019b0000-0000-7000-8000-000000000001")
STOP_MS, RESET_MS = 8_000, 12_000


async def _send_commands(simulation: Simulation) -> None:
    """Commands at fixed simulated times, sent like the later channel: another task on the loop."""

    async def wait_until(now_ms: int) -> None:
        while simulation.clock.now_ms < now_ms:  # noqa: ASYNC110 - follows the simulated clock
            await asyncio.sleep(0)

    on_a_mission, stopped = simulation.robots[0], simulation.robots[1]
    await wait_until(2_000)
    assert on_a_mission.start_mission(MISSION_ID, 8.0, 2.0) is None
    assert stopped.start_mission(MISSION_ID, 30.0, 20.0) is None
    await wait_until(STOP_MS)
    stopped.emergency_stop()
    await wait_until(RESET_MS)
    stopped.reset_emergency_stop()


def _run_with_commands() -> InMemorySink:
    sink = InMemorySink()
    simulation = Simulation(load_scenario(SCENARIO), sink, real_time_factor=0)

    async def run() -> None:
        await asyncio.gather(simulation.run(20.0), _send_commands(simulation))

    asyncio.run(run())
    return sink


def _payloads(sink: InMemorySink, robot_id: str, event_type: str) -> list[tuple[int, Event]]:
    return [
        (_t_ms(e), e["payload"])
        for e in _events(sink)
        if e["aggregate_id"] == robot_id and e["event_type"] == event_type
    ]


def test_the_same_commands_at_the_same_times_give_byte_identical_events() -> None:
    first = _run_with_commands()
    assert first.messages == _run_with_commands().messages
    assert first.messages != _run(load_scenario(SCENARIO), 20.0).messages


def test_events_of_a_run_with_commands_match_the_contracts() -> None:
    _assert_matches_the_contracts(_run_with_commands())


def test_telemetry_shows_the_mission_only_while_it_is_active() -> None:
    telemetry = _payloads(_run_with_commands(), "rbt-sim-amr-0001", "robot.telemetry.received")
    on_a_mission = [p for _, p in telemetry if p["operational_status"] == "EXECUTING_MISSION"]
    assert len(on_a_mission) > 5
    assert {p["mission"]["mission_id"] for p in on_a_mission} == {str(MISSION_ID)}
    progress = [p["mission"]["progress_percent"] for p in on_a_mission]
    assert progress == sorted(progress)
    assert progress[-1] > progress[0]

    others = [p for _, p in telemetry if p["operational_status"] != "EXECUTING_MISSION"]
    assert {p["mission"] for p in others} == {None}
    assert telemetry[-1][1]["operational_status"] == "MOVING"  # back on patrol


@pytest.mark.parametrize("event_type", ["robot.telemetry.received", "robot.heartbeat.received"])
def test_events_show_the_emergency_stop_until_the_reset(event_type: str) -> None:
    payloads = _payloads(_run_with_commands(), "rbt-sim-amr-0002", event_type)
    for t_ms, payload in payloads:
        stopped = payload["operational_status"] == "EMERGENCY_STOPPED"
        assert stopped is (STOP_MS <= t_ms < RESET_MS)
        if stopped and event_type == "robot.telemetry.received":
            assert payload["velocity"] == {"linear_x_mps": 0.0, "angular_z_radps": 0.0}
            assert payload["mission"] is None


def test_a_robot_stopped_on_its_dock_reports_the_stop_and_the_charge() -> None:
    sink = InMemorySink()
    simulation = Simulation(load_scenario(SCENARIO), sink, real_time_factor=0)
    robot = simulation.robots[0]
    robot.state.mode = Mode.CHARGING
    robot.state.battery_pct = 50.0
    robot.emergency_stop()
    asyncio.run(simulation.run(1.0))
    _, payload = _payloads(sink, robot.robot_id, "robot.telemetry.received")[-1]
    assert payload["operational_status"] == "EMERGENCY_STOPPED"
    assert payload["battery"]["charging"] is True


# --- hook of the command channel ----------------------------------------------------------------


def test_the_hook_runs_before_each_step_and_changes_no_event() -> None:
    sink = InMemorySink()
    simulation = Simulation(load_scenario(SCENARIO), sink, real_time_factor=0)
    first_robot = simulation.robots[0]
    seen: list[tuple[int, float]] = []
    simulation.before_step = lambda: seen.append((simulation.clock.now_ms, first_robot.state.x_m))
    asyncio.run(simulation.run(10.0))
    assert [now_ms for now_ms, _ in seen] == list(range(50, 10_001, 50))
    assert seen[0][1] == 2.0  # the robot has not moved yet
    assert sink.messages == _run(load_scenario(SCENARIO), 10.0).messages


def test_a_robot_is_online_except_during_its_network_drop() -> None:
    simulation = Simulation(load_scenario(SCENARIO), InMemorySink(), real_time_factor=0)
    offline_ms: list[int] = []

    def before_step() -> None:
        assert simulation.is_online("rbt-sim-amr-0001")
        if not simulation.is_online("rbt-sim-amr-0003"):
            offline_ms.append(simulation.clock.now_ms)

    simulation.before_step = before_step
    asyncio.run(simulation.run(100.0))
    assert offline_ms == list(range(60_000, 90_000, 50))


def test_the_second_hook_runs_after_each_step_and_changes_no_event() -> None:
    sink = InMemorySink()
    simulation = Simulation(load_scenario(SCENARIO), sink, real_time_factor=0)
    first_robot = simulation.robots[0]
    calls: list[str] = []
    positions_m: list[float] = []

    def after_step() -> None:
        calls.append("after")
        positions_m.append(first_robot.state.x_m)

    simulation.before_step = lambda: calls.append("before")
    simulation.after_step = after_step
    asyncio.run(simulation.run(10.0))
    assert calls == ["before", "after"] * 200
    assert positions_m[0] > 2.0  # the robot has already moved
    assert sink.messages == _run(load_scenario(SCENARIO), 10.0).messages


# --- manual driving (ADR-0027) ------------------------------------------------------------------

SESSION_ID = UUID("019b0000-0000-7000-8000-0000000000a1")


def _status_when_driven(linear_mps: float, angular_radps: float) -> str:
    """The status in the telemetry while someone drives robot 1 with these speeds."""
    sink = InMemorySink()
    simulation = Simulation(load_scenario(SCENARIO), sink, real_time_factor=0)
    robot = simulation.robots[0]
    assert robot.start_manual(SESSION_ID) is None
    sequence = itertools.count(1)
    simulation.before_step = lambda: _assert_accepted(
        robot.drive(SESSION_ID, next(sequence), linear_mps, angular_radps)
    )
    asyncio.run(simulation.run(1.0))
    _assert_matches_the_contracts(sink)
    _, payload = _payloads(sink, robot.robot_id, "robot.telemetry.received")[-1]
    assert payload["velocity"] == {"linear_x_mps": linear_mps, "angular_z_radps": angular_radps}
    status = payload["operational_status"]
    assert isinstance(status, str)
    return status


def _assert_accepted(accepted: bool) -> None:
    assert accepted


@pytest.mark.parametrize(
    ("linear_mps", "angular_radps", "status"),
    [
        (0.5, 0.0, "MOVING"),
        (-0.5, 0.0, "MOVING"),  # in reverse
        (0.0, -1.0, "MOVING"),  # turning on the spot
        (0.0, 0.0, "IDLE"),
    ],
)
def test_the_status_of_a_robot_driven_by_hand(
    linear_mps: float, angular_radps: float, status: str
) -> None:
    assert _status_when_driven(linear_mps, angular_radps) == status


def test_a_waiting_robot_is_idle() -> None:
    sink = InMemorySink()
    simulation = Simulation(load_scenario(SCENARIO), sink, real_time_factor=0)
    robot = simulation.robots[0]
    robot.start_manual(SESSION_ID)
    asyncio.run(simulation.run(10.0))
    assert robot.state.mode is Mode.WAITING
    _, payload = _payloads(sink, robot.robot_id, "robot.telemetry.received")[-1]
    assert payload["operational_status"] == "IDLE"

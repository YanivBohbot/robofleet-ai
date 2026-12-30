"""Manual driving over the command channel (ADR-0027), against a real WebSocket server.

One step of the test world is 50 ms. This is a simulation, not certified functional safety.
"""

import asyncio
import json
import logging
from typing import Any

import pytest
from channel_fakes import (
    ACCEPTED,
    FAR,
    IN_TIME,
    LATE,
    MISSION,
    NOW,
    OTHER_ROBOT,
    ROBOT,
    TIMEOUT_S,
    Json,
    World,
    connected,
    open_backend,
    running,
)

from robofleet_simulator.manual_driving import DrivingSession
from robofleet_simulator.robot import Mode, Robot

SESSION, OTHER_SESSION = (f"019b0000-0000-7000-8000-0000000000a{n}" for n in (1, 2))


def _order(sequence: int, linear_mps: float = 0.8, **changes: Any) -> Json:
    return {
        "robot_id": ROBOT,
        "session_id": SESSION,
        "sequence": sequence,
        "expires_at": IN_TIME,
        "linear_mps": linear_mps,
        "angular_radps": 0.0,
    } | changes


async def _all_received(world: World) -> None:
    """The robots have received everything sent so far. An order has no answer, a command has."""
    result = await world.backend.result_of("RESET_EMERGENCY_STOP", robot_id=OTHER_ROBOT)
    assert result == ACCEPTED


async def _drive(world: World, sequence: int, linear_mps: float = 0.8, **changes: Any) -> None:
    order = _order(sequence, linear_mps, **changes)
    await world.backend.send_raw(json.dumps({"event": "drive", "data": order}))
    await _all_received(world)


async def _start(world: World, session_id: str = SESSION) -> None:
    assert await world.backend.result_of("START_MANUAL", session_id=session_id) == ACCEPTED


async def _states(world: World, count: int) -> list[Json]:
    return [await world.backend.receive("driving_state") for _ in range(count)]


def _session(robot: Robot) -> DrivingSession:
    assert robot.driving is not None
    return robot.driving


def _mode(robot: Robot) -> Mode:
    return robot.state.mode


async def _cut_the_connection(world: World) -> asyncio.Event:
    """Close the connection. The channel connects again once the returned event is set."""
    reconnect = asyncio.Event()

    async def wait_for_the_test(_: float) -> None:
        await reconnect.wait()

    world.sleep = wait_for_the_test
    await world.backend.close_connection()
    await asyncio.wait_for(world.backend.close_codes.get(), TIMEOUT_S)
    return reconnect


# --- orders and states --------------------------------------------------------------------------


def test_an_order_moves_the_robot_and_the_backend_sees_where_it_is() -> None:
    async def test(world: World) -> None:
        await _start(world)
        world.step(2)
        [state] = await _states(world, 1)
        assert state == {
            "robot_id": ROBOT,
            "session_id": SESSION,
            "state": "DRIVING",
            "end_reason": None,
            "last_sequence": 0,
            "pose": {"frame_id": "map", "x_m": 2.0, "y_m": 2.0, "yaw_rad": 0.0},
            "velocity": {"linear_x_mps": 0.0, "angular_z_radps": 0.0},
        }
        await _drive(world, 7, -0.8, angular_radps=0.4)
        world.step(2)
        [state] = await _states(world, 1)
        assert state["last_sequence"] == 7
        assert state["velocity"] == {"linear_x_mps": -0.8, "angular_z_radps": 0.4}
        assert state["pose"] == {"frame_id": "map", "x_m": 1.92, "y_m": 1.9992, "yaw_rad": 0.04}

    connected(test)


def test_a_state_is_sent_10_times_per_second_only_while_someone_drives() -> None:
    async def test(world: World) -> None:
        world.step(20)
        await _start(world)
        for sequence in range(1, 11):  # 1 s
            await _drive(world, sequence)
            world.step(2)
            await _states(world, 1)
        await _all_received(world)  # nothing else was sent

    connected(test)


@pytest.mark.parametrize(("dt_ms", "states_per_s"), [(10, 10), (50, 10), (100, 10), (500, 2)])
def test_the_rate_of_the_states_follows_the_step_of_the_scenario(
    dt_ms: int, states_per_s: int
) -> None:
    async def main() -> None:
        async with open_backend() as backend:
            world = World(backend, dt_ms=dt_ms)
            async with running(world.channel):
                await backend.receive("hello")
                await _start(world)
                for _ in range(1000 // dt_ms):
                    world.channel.after_step()  # the robots stand still: only the rate matters
                await _states(world, states_per_s)
                await _all_received(world)

    asyncio.run(main())


def test_a_silent_driver_halts_the_robot_then_loses_it() -> None:
    async def test(world: World) -> None:
        robot = world.robot
        await _start(world)
        await _drive(world, 1)
        world.step(6)
        assert robot.state.linear_mps == 0.8
        world.step()
        assert robot.state.linear_mps == 0
        world.step(93)
        states = await _states(world, 50)
        assert [s["state"] for s in states] == ["DRIVING"] * 3 + ["HALTED"] * 46 + ["ENDED"]
        assert {s["end_reason"] for s in states[:-1]} == {None}
        assert states[-1]["end_reason"] == "no_orders"
        assert states[-1]["last_sequence"] == 1
        assert _mode(robot) is Mode.WAITING
        world.step(40)
        await _all_received(world)  # ENDED was the last one

    connected(test)


IGNORED_ORDERS = {
    "late": _order(2, expires_at=LATE),
    "replayed": _order(1),
    "wrong session": _order(2, session_id=OTHER_SESSION),
    "unknown robot": _order(2, robot_id="rbt-nobody"),
    "too fast": _order(2, 1.2),
    "NaN": _order(2, float("nan")),
    "infinite": _order(2, float("inf")),
}


@pytest.mark.parametrize("order", IGNORED_ORDERS.values(), ids=IGNORED_ORDERS.keys())
def test_an_ignored_order_has_no_answer_and_does_not_restart_the_300_ms(order: Json) -> None:
    async def test(world: World) -> None:
        await _start(world)
        await _drive(world, 1, 0.5)
        world.step(6)
        await _states(world, 3)
        await world.backend.send_raw(json.dumps({"event": "drive", "data": order}))
        await _all_received(world)
        world.step()
        assert world.robot.state.linear_mps == 0
        assert _session(world.robot).last_sequence == 1
        assert len(world.backend.requests) == 1  # the connection stays open

    connected(test)


def test_an_order_is_still_in_time_at_its_expiry() -> None:
    async def test(world: World) -> None:
        await _start(world)
        await _drive(world, 1, expires_at=NOW)
        assert _session(world.robot).last_sequence == 1

    connected(test)


@pytest.mark.parametrize(
    "order",
    [
        _order(0),
        _order(1) | {"sequence": "secret-content"},
        _order(1) | {"linear_mps": "secret-content"},
        _order(1) | {"expires_at": "2026-02-30T10:00:00Z"},
        {k: v for k, v in _order(1).items() if k != "session_id"},
    ],
)
def test_an_invalid_order_closes_the_connection_and_is_not_logged(
    order: Json, caplog: pytest.LogCaptureFixture
) -> None:
    async def test(world: World) -> None:
        await _start(world)
        await world.backend.send_raw(json.dumps({"event": "drive", "data": order}))
        assert await asyncio.wait_for(world.backend.close_codes.get(), TIMEOUT_S) == 1008
        assert _session(world.robot).last_sequence == 0

    caplog.set_level(logging.INFO)
    connected(test)
    logs = [r.getMessage() + str(r.__dict__) for r in caplog.records if "robofleet" in r.name]
    assert any("invalid message" in line for line in logs)
    assert not any("secret-content" in line for line in logs)


# --- commands -----------------------------------------------------------------------------------


def test_released_control_is_answered_then_the_end_is_told_once() -> None:
    async def test(world: World) -> None:
        await _start(world)
        await _drive(world, 3)
        world.step()
        assert await world.backend.result_of("END_MANUAL", session_id=SESSION) == ACCEPTED
        [end] = await _states(world, 1)
        assert (end["session_id"], end["state"], end["end_reason"]) == (
            SESSION,
            "ENDED",
            "released",
        )
        assert end["last_sequence"] == 3
        assert end["velocity"] == {"linear_x_mps": 0.0, "angular_z_radps": 0.0}
        world.step(10)
        assert _mode(world.robot) is Mode.PATROLLING
        await _all_received(world)

    connected(test)


def test_an_emergency_stop_is_answered_then_ends_the_session() -> None:
    async def test(world: World) -> None:
        robot = world.robot
        await _start(world)
        await _drive(world, 1, -1.0)
        world.step(2)
        await _states(world, 1)
        assert await world.backend.result_of("EMERGENCY_STOP") == ACCEPTED
        [end] = await _states(world, 1)
        assert (end["state"], end["end_reason"]) == ("ENDED", "emergency_stop")

        # The key is still held down, during the stop and after the reset.
        for sequence in range(2, 6):
            await _drive(world, sequence, -1.0)
            world.step(2)
            assert robot.state.linear_mps == 0
        assert await world.backend.result_of("RESET_EMERGENCY_STOP") == ACCEPTED
        for sequence in range(6, 10):
            await _drive(world, sequence, -1.0)
            world.step(2)
            assert robot.state.linear_mps >= 0  # its patrol, never the reverse of the old driver
        assert _mode(robot) is Mode.PATROLLING

    connected(test)


def test_a_new_session_replaces_the_current_one() -> None:
    async def test(world: World) -> None:
        await _start(world)
        await _drive(world, 40)
        world.step()
        await _start(world, OTHER_SESSION)
        [end] = await _states(world, 1)
        assert (end["session_id"], end["end_reason"]) == (SESSION, "replaced")
        await _drive(world, 41)
        world.step()
        assert world.robot.state.linear_mps == 0
        [state] = await _states(world, 1)
        assert (state["session_id"], state["last_sequence"]) == (OTHER_SESSION, 0)

    connected(test)


def test_a_session_that_ended_cannot_start_again() -> None:
    async def test(world: World) -> None:
        backend = world.backend
        await _start(world)
        await _start(world)  # still active: accepted, and it goes on
        await backend.result_of("END_MANUAL", session_id=SESSION)
        await _states(world, 1)
        for robot_id in (ROBOT, OTHER_ROBOT):
            result = await backend.result_of("START_MANUAL", robot_id=robot_id, session_id=SESSION)
            assert result == ("REJECTED", "invalid_command")
        assert world.robot.driving is None

    connected(test)


def test_a_refused_session_can_be_asked_again() -> None:
    async def test(world: World) -> None:
        backend = world.backend
        await backend.result_of("EMERGENCY_STOP")
        result = await backend.result_of("START_MANUAL", session_id=SESSION)
        assert result == ("REJECTED", "emergency_stop_active")
        await backend.result_of("RESET_EMERGENCY_STOP")
        await _start(world)

    connected(test)


def test_the_robot_gives_its_reason_to_refuse() -> None:
    async def test(world: World) -> None:
        backend = world.backend
        result = await backend.result_of("END_MANUAL", session_id=SESSION)
        assert result == ("REJECTED", "unknown_session")
        await _start(world)
        result = await backend.result_of("START_MISSION", mission_id=MISSION, target=FAR)
        assert result == ("REJECTED", "manual_control_active")
        on_a_mission = {"robot_id": OTHER_ROBOT}
        await backend.result_of("START_MISSION", mission_id=MISSION, target=FAR, **on_a_mission)
        result = await backend.result_of("START_MANUAL", session_id=OTHER_SESSION, **on_a_mission)
        assert result == ("REJECTED", "another_mission_active")

    connected(test)


@pytest.mark.parametrize(
    ("type_", "details"),
    [
        ("START_MANUAL", {}),
        ("START_MANUAL", {"session_id": None}),
        ("START_MANUAL", {"session_id": SESSION, "mission_id": MISSION}),
        ("START_MANUAL", {"session_id": SESSION, "target": FAR}),
        ("END_MANUAL", {}),
        ("END_MANUAL", {"session_id": SESSION, "mission_id": MISSION}),
        ("START_MISSION", {"mission_id": MISSION, "target": FAR, "session_id": SESSION}),
        ("CANCEL_MISSION", {"mission_id": MISSION, "session_id": SESSION}),
        ("EMERGENCY_STOP", {"session_id": SESSION}),
        ("RESET_EMERGENCY_STOP", {"session_id": SESSION}),
    ],
)
def test_a_wrong_combination_is_an_invalid_command(type_: str, details: Json) -> None:
    async def test(world: World) -> None:
        assert await world.backend.result_of(type_, **details) == ("REJECTED", "invalid_command")
        assert _mode(world.robot) is Mode.PATROLLING

    connected(test)


def test_a_late_start_or_release_is_not_executed() -> None:
    async def test(world: World) -> None:
        late = {"session_id": SESSION, "expires_at": LATE}
        assert await world.backend.result_of("START_MANUAL", **late) == ("REJECTED", "expired")
        assert world.robot.driving is None
        await _start(world)
        assert await world.backend.result_of("END_MANUAL", **late) == ("REJECTED", "expired")
        assert _mode(world.robot) is Mode.MANUAL

    connected(test)


# --- cut and simulated network drop -------------------------------------------------------------


def test_a_robot_that_loses_its_connection_halts_then_waits() -> None:
    async def test(world: World) -> None:
        robot = world.robot
        await _start(world)
        await _drive(world, 1, 1.0)
        reconnect = await _cut_the_connection(world)
        world.step(6)
        assert robot.state.linear_mps == 1.0
        world.step()
        assert robot.state.linear_mps == 0
        world.step(93)
        assert _mode(robot) is Mode.WAITING
        x_m = robot.state.x_m
        world.step(2000)
        assert _mode(robot) is Mode.WAITING
        assert robot.state.x_m == x_m

        reconnect.set()
        await world.backend.receive("hello")
        world.step(4)
        [end] = await _states(world, 1)
        assert (end["state"], end["end_reason"]) == ("ENDED", "no_orders")
        await _all_received(world)  # told once

    connected(test)


def test_a_robot_in_a_drop_receives_no_order_and_sends_no_state() -> None:
    async def test(world: World) -> None:
        backend, robot = world.backend, world.robot
        await _start(world)
        await _drive(world, 1)
        world.in_drop.add(ROBOT)
        world.step(6)
        await _drive(world, 2)
        world.step()
        assert robot.state.linear_mps == 0
        assert _session(robot).last_sequence == 1
        world.step(93)
        assert _mode(robot) is Mode.WAITING
        await backend.command("START_MANUAL", session_id=OTHER_SESSION)
        await _all_received(world)  # no state and no answer came before this one

        world.in_drop.clear()
        world.step(4)
        hello = await backend.receive("hello")
        assert [r["robot_id"] for r in hello["robots"]] == [ROBOT]
        [end] = await _states(world, 1)
        assert (end["session_id"], end["end_reason"]) == (SESSION, "no_orders")
        await _all_received(world)
        await _start(world, OTHER_SESSION)

    connected(test)


# --- measured stop ------------------------------------------------------------------------------


def _halts(caplog: pytest.LogCaptureFixture) -> list[Json]:
    records = [
        r for r in caplog.records if r.getMessage() == "no valid driving order, robot halted"
    ]
    return [r.__dict__["fields"] for r in records]


def _step_in_real_time(world: World, count: int) -> None:
    for _ in range(count):
        world.now_s += 0.05
        world.step()


def test_a_halt_is_logged_once_with_the_real_time_since_the_last_order(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def test(world: World) -> None:
        await _start(world)
        await _drive(world, 8)
        world.now_s += 0.012  # the time of the clock, not the sum of the steps
        _step_in_real_time(world, 6)
        assert _halts(caplog) == []
        _step_in_real_time(world, 20)
        assert _halts(caplog) == [
            {"robot_id": ROBOT, "session_id": SESSION, "last_sequence": 8, "silence_s": 0.362}
        ]
        await _states(world, 13)
        await _drive(world, 9)
        _step_in_real_time(world, 20)
        assert [halt["last_sequence"] for halt in _halts(caplog)] == [8, 9]

    caplog.set_level(logging.INFO)
    connected(test)


def test_a_halt_without_a_connection_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    async def test(world: World) -> None:
        await _start(world)
        await _drive(world, 1)
        await _cut_the_connection(world)
        _step_in_real_time(world, 7)
        assert [halt["silence_s"] for halt in _halts(caplog)] == [0.35]

    caplog.set_level(logging.INFO)
    connected(test)


def test_an_order_that_comes_right_after_the_halt_does_not_hide_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def test(world: World) -> None:
        await _start(world)
        await _drive(world, 1)
        for _ in range(7):  # without after_step: the engine may wait for Kafka in between
            world.robot.step(0.05)
        world.now_s += 0.35
        await _drive(world, 2)
        assert [halt["last_sequence"] for halt in _halts(caplog)] == [1]

    caplog.set_level(logging.INFO)
    connected(test)


def test_a_robot_that_was_never_moved_or_was_stopped_logs_no_halt(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def test(world: World) -> None:
        await _start(world)
        world.step(20)  # no order yet
        await _states(world, 10)
        await _drive(world, 1)
        await _start(world, OTHER_SESSION)  # replaced: the order was not for this session
        world.step(20)
        await _states(world, 11)
        await _drive(world, 1, session_id=OTHER_SESSION)
        await world.backend.result_of("EMERGENCY_STOP")
        world.step(20)
        assert _halts(caplog) == []

    caplog.set_level(logging.INFO)
    connected(test)

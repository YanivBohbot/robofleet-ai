"""Unit tests for the clock, ids, scenario validation and the robot models."""

import asyncio
import math
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from robofleet_simulator.clock import SimClock
from robofleet_simulator.ids import rfc3339_ms, unix_ms, uuid7
from robofleet_simulator.robot import LOW_BATTERY_PCT, Mode, Robot, wrap_angle
from robofleet_simulator.scenario import Pose, RobotSpec, Scenario, load_scenario

SCENARIO = Path(__file__).resolve().parents[1] / "scenarios" / "warehouse-1.yaml"


# --- clock --------------------------------------------------------------------------------------


def test_clock_time_is_exact_integer_milliseconds() -> None:
    clock = SimClock(dt_ms=50)

    async def advance() -> None:
        for _ in range(3_000_000 // 50):
            await clock.tick()

    asyncio.run(advance())
    assert clock.now_ms == 3_000_000  # 50 min, no float drift
    assert clock.now_s == 3000.0


def test_paced_clock_takes_real_time_without_changing_sim_time() -> None:
    clock = SimClock(dt_ms=50, real_time_factor=10.0)  # 10 steps = 0.5 s sim = 0.05 s real

    async def advance() -> float:
        loop = asyncio.get_running_loop()
        start = loop.time()
        for _ in range(10):
            await clock.tick()
        return loop.time() - start

    elapsed = asyncio.run(advance())
    assert clock.now_ms == 500
    # Lower bound only (a loaded CI runner may be slower); Windows timers can wake ~1 ms early.
    assert elapsed >= 0.04


@pytest.mark.parametrize(("dt_ms", "rtf"), [(0, 0.0), (-5, 0.0), (50, -1.0)])
def test_clock_rejects_bad_settings(dt_ms: int, rtf: float) -> None:
    with pytest.raises(ValueError, match="must be"):
        SimClock(dt_ms=dt_ms, real_time_factor=rtf)


# --- ids ----------------------------------------------------------------------------------------


def test_uuid7_layout_and_determinism() -> None:
    ts = unix_ms(datetime(2026, 1, 1, 8, 0, 0, 250_000, tzinfo=UTC))
    first = uuid7(ts, np.random.Generator(np.random.PCG64(7)))
    again = uuid7(ts, np.random.Generator(np.random.PCG64(7)))
    parsed = uuid.UUID(first)
    assert first == again
    assert parsed.version == 7
    assert parsed.variant == uuid.RFC_4122
    assert parsed.int >> 80 == ts


def test_uuid7_rejects_timestamps_outside_48_bits() -> None:
    with pytest.raises(ValueError, match="48 bits"):
        uuid7(1 << 48, np.random.Generator(np.random.PCG64(0)))


def test_timestamps_are_rfc3339_utc_with_milliseconds() -> None:
    instant = datetime(2026, 1, 1, 8, 0, 0, 5_000, tzinfo=UTC)
    assert rfc3339_ms(instant) == "2026-01-01T08:00:00.005Z"
    assert unix_ms(instant) == 1_767_254_400_005


# --- scenario -----------------------------------------------------------------------------------


def _raw() -> dict[str, Any]:
    return load_scenario(SCENARIO).model_dump(mode="json")


def test_the_mvp_scenario_loads() -> None:
    scenario = load_scenario(SCENARIO)
    assert len(scenario.robots) == 5
    assert scenario.epoch == datetime(2026, 1, 1, 8, tzinfo=UTC)
    assert scenario.period_steps(scenario.telemetry_hz) == 10


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"surprise": 1}, "Extra inputs"),
        ({"telemetry_hz": 3}, "whole number"),
        ({"telemetry_hz": 40}, "whole number"),
        ({"epoch": "2026-01-01T08:00:00+02:00"}, "UTC"),
        ({"epoch": "2026-01-01T08:00:00"}, "UTC"),
    ],
)
def test_scenario_rejects_invalid_settings(change: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Scenario.model_validate({**_raw(), **change})


def test_scenario_rejects_unknown_references() -> None:
    raw = _raw()
    raw["robots"][0]["route"] = ["A", "Z"]
    with pytest.raises(ValidationError, match="unknown waypoints"):
        Scenario.model_validate(raw)
    raw = _raw()
    raw["failures"][0]["robot_id"] = "rbt-nobody"
    with pytest.raises(ValidationError, match="unknown robot"):
        Scenario.model_validate(raw)
    raw = _raw()
    raw["robots"][1]["robot_id"] = raw["robots"][0]["robot_id"]
    with pytest.raises(ValidationError, match="unique"):
        Scenario.model_validate(raw)


# --- robot --------------------------------------------------------------------------------------


def _robot(x_m: float, y_m: float, yaw_rad: float, route: dict[str, tuple[float, float]]) -> Robot:
    spec = RobotSpec(
        robot_id="rbt-test",
        serial="T-1",
        model="sim-amr-v1",
        start=Pose(x_m=x_m, y_m=y_m, yaw_rad=yaw_rad),
        route=list(route),
    )
    return Robot(
        spec=spec,
        waypoints=route,
        dock=(0.0, 0.0),
        bounds=(50.0, 50.0),
        ambient_c=22.0,
        rng=np.random.Generator(np.random.PCG64(1)),
    )


def test_wrap_angle_stays_in_minus_pi_pi() -> None:
    for angle in (-10.0, -math.pi, 0.0, 3.5, 4 * math.pi + 0.1):
        wrapped = wrap_angle(angle)
        assert -math.pi <= wrapped <= math.pi
        assert math.isclose(math.sin(wrapped), math.sin(angle), abs_tol=1e-12)


def test_robot_drives_straight_to_a_waypoint_ahead() -> None:
    robot = _robot(0.0, 5.0, 0.0, {"A": (10.0, 5.0)})
    for _ in range(40):  # 2 s
        robot.step(0.05)
    assert 1.5 < robot.state.x_m < 2.5  # about 1.2 m/s after the speed limit
    assert robot.state.y_m == pytest.approx(5.0)
    assert robot.state.yaw_rad == pytest.approx(0.0)


def test_robot_turns_toward_a_waypoint_behind() -> None:
    robot = _robot(10.0, 10.0, 0.0, {"A": (0.0, 10.0)})
    for _ in range(60):
        robot.step(0.05)
    assert abs(abs(robot.state.yaw_rad) - math.pi) < 0.05
    assert robot.state.x_m < 10.0


def test_low_battery_sends_the_robot_to_its_dock_to_charge() -> None:
    robot = _robot(3.0, 4.0, 0.0, {"A": (40.0, 40.0)})
    robot.state.battery_pct = LOW_BATTERY_PCT
    for _ in range(200):
        robot.step(0.05)
    assert robot.state.mode is Mode.CHARGING
    level = robot.state.battery_pct
    robot.step(0.05)
    assert robot.state.battery_pct > level
    assert robot.state.linear_mps == 0.0


def test_temperature_rises_under_load_toward_ambient_plus_load() -> None:
    robot = _robot(0.0, 0.0, 0.785, {"A": (49.0, 49.0)})
    for _ in range(600):  # 30 s
        robot.step(0.05)
    assert 22.0 < robot.state.temperature_c < 22.0 + 12.0 * 1.2


def test_robot_never_leaves_the_map() -> None:
    robot = _robot(49.9, 49.9, 0.785, {"A": (60.0, 60.0)})
    for _ in range(100):
        robot.step(0.05)
    assert robot.state.x_m <= 50.0
    assert robot.state.y_m <= 50.0

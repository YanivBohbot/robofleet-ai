"""Safety controller tests: speed limits, emergency stop latch, acceptance and the watchdog.

This is a simulated safety controller, not certified functional safety.
"""

import ast
import math
from pathlib import Path

import pytest

from robofleet_simulator import safety_controller
from robofleet_simulator.safety_controller import (
    MAX_ANGULAR_RADPS,
    MAX_LINEAR_MPS,
    MAX_MANUAL_ANGULAR_RADPS,
    MAX_MANUAL_LINEAR_MPS,
    Refusal,
    SafetyController,
    Watchdog,
)


def _controller() -> SafetyController:
    return SafetyController(width_m=40.0, height_m=25.0)


def _check(
    controller: SafetyController,
    x_m: float = 10.0,
    y_m: float = 10.0,
    *,
    docking: bool = False,
    battery_low: bool = False,
    mission_active: bool = False,
    manual_active: bool = False,
) -> Refusal | None:
    return controller.check_mission(
        x_m,
        y_m,
        docking=docking,
        battery_low=battery_low,
        mission_active=mission_active,
        manual_active=manual_active,
    )


def test_a_speed_within_the_limits_is_unchanged() -> None:
    assert _controller().limit_speed(0.7, -0.4) == (0.7, -0.4)


@pytest.mark.parametrize("sign", [1, -1])
def test_a_speed_over_the_limits_is_clamped(sign: int) -> None:
    limited = _controller().limit_speed(sign * 9.0, sign * 9.0)
    assert limited == (sign * MAX_LINEAR_MPS, sign * MAX_ANGULAR_RADPS)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_a_speed_that_is_not_a_number_stops_the_robot(bad: float) -> None:
    assert _controller().limit_speed(bad, 0.1) == (0.0, 0.0)
    assert _controller().limit_speed(0.1, bad) == (0.0, 0.0)


def test_the_emergency_stop_is_latched_until_the_reset() -> None:
    controller = _controller()
    controller.trigger_emergency_stop()
    controller.trigger_emergency_stop()
    assert controller.limit_speed(1.0, 1.0) == (0.0, 0.0)
    assert controller.limit_speed(1.0, 1.0) == (0.0, 0.0)

    controller.reset_emergency_stop()
    controller.reset_emergency_stop()
    assert not controller.emergency_stopped
    assert controller.limit_speed(1.0, 1.0) == (1.0, 1.0)


@pytest.mark.parametrize(("x_m", "y_m"), [(0.0, 0.0), (40.0, 25.0), (12.5, 3.0)])
def test_a_point_inside_or_on_the_edge_is_accepted(x_m: float, y_m: float) -> None:
    assert _check(_controller(), x_m, y_m) is None


@pytest.mark.parametrize("bad", [-0.01, 40.01, math.nan, math.inf, -math.inf])
def test_a_point_outside_the_warehouse_is_refused(bad: float) -> None:
    assert _check(_controller(), x_m=bad) is Refusal.OUTSIDE_WAREHOUSE
    assert _check(_controller(), y_m=bad) is Refusal.OUTSIDE_WAREHOUSE


def test_each_robot_condition_has_its_own_refusal() -> None:
    controller = _controller()
    assert _check(controller, battery_low=True) is Refusal.LOW_BATTERY
    assert _check(controller, docking=True) is Refusal.CHARGING_OR_RETURNING
    assert _check(controller, mission_active=True) is Refusal.ANOTHER_MISSION_ACTIVE
    controller.trigger_emergency_stop()
    assert _check(controller) is Refusal.EMERGENCY_STOP_ACTIVE


def test_a_robot_going_to_its_dock_says_so_even_though_its_battery_is_low() -> None:
    refusal = _check(_controller(), docking=True, battery_low=True)
    assert refusal is Refusal.CHARGING_OR_RETURNING


def test_a_robot_driven_by_hand_says_so_even_when_its_battery_is_low() -> None:
    refusal = _check(_controller(), manual_active=True, battery_low=True)
    assert refusal is Refusal.MANUAL_CONTROL_ACTIVE


# --- manual driving -----------------------------------------------------------------------------


def test_manual_driving_is_refused_during_a_stop_near_the_dock_and_on_a_mission() -> None:
    controller = _controller()
    assert controller.check_manual(docking=False, mission_active=False) is None
    docking = controller.check_manual(docking=True, mission_active=False)
    assert docking is Refusal.CHARGING_OR_RETURNING
    on_a_mission = controller.check_manual(docking=False, mission_active=True)
    assert on_a_mission is Refusal.ANOTHER_MISSION_ACTIVE
    controller.trigger_emergency_stop()
    stopped = controller.check_manual(docking=False, mission_active=False)
    assert stopped is Refusal.EMERGENCY_STOP_ACTIVE


def test_the_limits_of_manual_driving_are_the_documented_ones() -> None:
    assert (MAX_MANUAL_LINEAR_MPS, MAX_MANUAL_ANGULAR_RADPS) == (1.0, 1.5)


@pytest.mark.parametrize("speeds", [(1.0, 1.5), (-1.0, -1.5), (0.0, 0.0), (0.3, -0.2)])
def test_a_manual_order_within_the_limits_is_allowed(speeds: tuple[float, float]) -> None:
    assert _controller().allows_manual_speed(*speeds)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf, 1.51, -1.51])
def test_a_manual_order_outside_the_limits_or_not_finite_is_not_allowed(bad: float) -> None:
    assert not _controller().allows_manual_speed(bad, 0.0)
    assert not _controller().allows_manual_speed(0.0, bad)


def test_a_manual_order_faster_than_1_mps_is_not_allowed() -> None:
    # Slower than the limit of a robot that navigates by itself.
    assert not _controller().allows_manual_speed(1.01, 0.0)
    assert not _controller().allows_manual_speed(-1.01, 0.0)


@pytest.mark.parametrize("dt_ms", [1, 7, 10, 20, 50, 100, 300])
def test_the_watchdog_lets_the_robot_move_for_300_ms_and_not_one_step_more(dt_ms: int) -> None:
    watchdog = Watchdog()
    allowed_steps = 300 // dt_ms
    for _ in range(allowed_steps):
        watchdog.advance(dt_ms / 1000)
        assert not watchdog.must_stop
    watchdog.advance(dt_ms / 1000)
    assert watchdog.must_stop


@pytest.mark.parametrize("dt_ms", [1, 7, 10, 20, 50, 100])
def test_the_watchdog_gives_the_session_up_after_5_s(dt_ms: int) -> None:
    watchdog = Watchdog()
    steps = math.ceil(5000 / dt_ms)
    for _ in range(steps - 1):
        watchdog.advance(dt_ms / 1000)
    assert not watchdog.gives_up
    watchdog.advance(dt_ms / 1000)
    assert watchdog.gives_up


def test_an_accepted_order_restarts_the_watchdog() -> None:
    watchdog = Watchdog()
    watchdog.advance(0.35)
    watchdog.restart()
    assert not watchdog.must_stop
    watchdog.advance(0.3)
    assert not watchdog.must_stop


def test_the_safety_module_imports_no_network_clock_or_file_code() -> None:
    # The stop must work without Kafka, the backend or the network (ADR-0008).
    tree = ast.parse(Path(safety_controller.__file__).read_text(encoding="utf-8"))
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module or "." for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert imported <= {"math", "dataclasses", "enum"}

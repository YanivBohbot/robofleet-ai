"""Robot tests: manual driving (ADR-0027), step by step.

One step is 50 ms. This is a simulated safety controller, not certified functional safety.
"""

import math
from uuid import UUID

import numpy as np
import pytest

from robofleet_simulator.manual_driving import DrivingSession, DrivingState, EndReason
from robofleet_simulator.robot import LOW_BATTERY_PCT, Mode, Robot
from robofleet_simulator.safety_controller import Refusal
from robofleet_simulator.scenario import Pose, RobotSpec

DT_S = 0.05
SESSION = UUID("019b0000-0000-7000-8000-0000000000a1")
OTHER_SESSION = UUID("019b0000-0000-7000-8000-0000000000a2")
MISSION = UUID("019b0000-0000-7000-8000-000000000001")
PATROL_POINT = (30.0, 20.0)


def _robot(x_m: float = 10.0, y_m: float = 10.0, yaw_rad: float = 0.0) -> Robot:
    spec = RobotSpec(
        robot_id="rbt-test",
        serial="T-1",
        model="sim-amr-v1",
        start=Pose(x_m=x_m, y_m=y_m, yaw_rad=yaw_rad),
        route=["A"],
    )
    return Robot(
        spec=spec,
        waypoints={"A": PATROL_POINT},
        dock=(1.0, 1.0),
        bounds=(40.0, 25.0),
        ambient_c=22.0,
        rng=np.random.Generator(np.random.PCG64(1)),
    )


def _driven_robot(x_m: float = 10.0, y_m: float = 10.0, yaw_rad: float = 0.0) -> Robot:
    robot = _robot(x_m, y_m, yaw_rad)
    assert robot.start_manual(SESSION) is None
    return robot


def _waiting_robot() -> Robot:
    robot = _driven_robot()
    _steps(robot, 100)
    assert _mode(robot) is Mode.WAITING
    return robot


def _steps(robot: Robot, count: int) -> None:
    for _ in range(count):
        robot.step(DT_S)


def _mode(robot: Robot) -> Mode:
    # A function call, so mypy does not assume the mode is still the last one asserted.
    return robot.state.mode


def _session(robot: Robot) -> DrivingSession:
    assert robot.driving is not None
    return robot.driving


def _ended(robot: Robot) -> tuple[UUID, EndReason | None]:
    assert robot.driving is None
    assert robot.last_driving is not None
    assert robot.last_driving.state is DrivingState.ENDED
    return robot.last_driving.session_id, robot.last_driving.end_reason


def _speeds(robot: Robot) -> tuple[float, float]:
    return robot.state.linear_mps, robot.state.angular_radps


def _pose(robot: Robot) -> tuple[float, float, float]:
    return robot.state.x_m, robot.state.y_m, robot.state.yaw_rad


def _assert_stands_still(robot: Robot, steps: int) -> None:
    before = _pose(robot)
    for _ in range(steps):
        robot.step(DT_S)
        assert _speeds(robot) == (0.0, 0.0)
    assert _pose(robot) == before


# --- orders -------------------------------------------------------------------------------------


def test_the_robot_stands_still_until_the_first_order() -> None:
    robot = _robot()
    _steps(robot, 20)
    assert robot.state.linear_mps > 0  # on patrol
    assert robot.start_manual(SESSION) is None
    assert _mode(robot) is Mode.MANUAL
    assert _speeds(robot) == (0.0, 0.0)
    _assert_stands_still(robot, 40)
    assert _session(robot).last_sequence == 0


def test_an_order_moves_the_robot_at_the_wanted_speeds() -> None:
    robot = _driven_robot()
    assert robot.drive(SESSION, 1, 0.8, 0.5)
    _steps(robot, 1)
    assert _speeds(robot) == (0.8, 0.5)
    assert _pose(robot) == pytest.approx((10.04, 10.0, 0.025))
    assert _session(robot).last_sequence == 1


def test_a_negative_speed_reverses() -> None:
    robot = _driven_robot()
    assert robot.drive(SESSION, 1, -1.0, 0.0)
    _steps(robot, 4)
    assert robot.state.x_m == pytest.approx(9.8)


def test_orders_at_10_hz_drive_without_a_stop() -> None:
    robot = _driven_robot()
    for sequence in range(1, 101):
        assert robot.drive(SESSION, sequence, 0.5, 0.0)
        for _ in range(2):
            robot.step(DT_S)
            assert _speeds(robot) == (0.5, 0.0)
    assert robot.state.x_m == pytest.approx(15.0)


def test_an_order_to_stand_still_keeps_the_session() -> None:
    robot = _driven_robot()
    for sequence in range(1, 201):  # 20 s, far more than the 5 s of silence
        assert robot.drive(SESSION, sequence, 0.0, 0.0)
        _steps(robot, 2)
    assert _session(robot).state is DrivingState.DRIVING
    assert _pose(robot) == (10.0, 10.0, 0.0)


# --- watchdog -----------------------------------------------------------------------------------


def test_the_robot_stops_at_the_first_step_after_300_ms_of_silence() -> None:
    robot = _driven_robot()
    robot.drive(SESSION, 1, 1.0, 0.7)
    for step in range(1, 7):  # 50, 100, ... 300 ms
        robot.step(DT_S)
        assert _speeds(robot) == (1.0, 0.7), f"at {step * 50} ms"
        assert _session(robot).state is DrivingState.DRIVING
    robot.step(DT_S)  # 350 ms
    assert _speeds(robot) == (0.0, 0.0)
    assert _session(robot).state is DrivingState.HALTED
    _assert_stands_still(robot, 90)


def test_the_300_ms_start_again_at_each_accepted_order() -> None:
    robot = _driven_robot()
    for sequence in range(1, 50):  # float sums at many different totals
        robot.drive(SESSION, sequence, 1.0, 0.0)
        _steps(robot, 6)
        assert robot.state.linear_mps == 1.0
    robot.step(DT_S)
    assert robot.state.linear_mps == 0.0


def test_a_newer_order_moves_a_halted_robot_again() -> None:
    robot = _driven_robot()
    robot.drive(SESSION, 1, 1.0, 0.0)
    _steps(robot, 50)
    assert _session(robot).state is DrivingState.HALTED
    assert robot.drive(SESSION, 2, 0.6, 0.0)
    _steps(robot, 1)
    assert _speeds(robot) == (0.6, 0.0)
    assert _session(robot).state is DrivingState.DRIVING


IGNORED_ORDERS = {
    "replayed": (SESSION, 5, 1.0, 0.0),
    "older": (SESSION, 4, 1.0, 0.0),
    "wrong session": (OTHER_SESSION, 6, 1.0, 0.0),
    "too fast": (SESSION, 6, 1.01, 0.0),
    "too fast backwards": (SESSION, 6, -1.01, 0.0),
    "turns too fast": (SESSION, 6, 0.0, 1.51),
    "NaN speed": (SESSION, 6, math.nan, 0.0),
    "NaN turn": (SESSION, 6, 0.0, math.nan),
    "infinite": (SESSION, 6, math.inf, 0.0),
}


@pytest.mark.parametrize("order", IGNORED_ORDERS.values(), ids=IGNORED_ORDERS.keys())
def test_an_ignored_order_does_not_keep_the_robot_moving(
    order: tuple[UUID, int, float, float],
) -> None:
    robot = _driven_robot()
    assert robot.drive(SESSION, 5, 0.5, 0.0)
    for _ in range(6):
        assert not robot.drive(*order)
        robot.step(DT_S)
        assert _speeds(robot) == (0.5, 0.0)  # still the last accepted order
    assert not robot.drive(*order)
    robot.step(DT_S)
    assert _speeds(robot) == (0.0, 0.0)
    assert _session(robot).last_sequence == 5


def test_an_ignored_order_does_not_use_its_sequence_number() -> None:
    robot = _driven_robot()
    assert not robot.drive(SESSION, 7, 5.0, 0.0)
    assert robot.drive(SESSION, 7, 0.5, 0.0)


def test_an_order_without_a_session_does_nothing() -> None:
    robot = _robot()
    assert not robot.drive(SESSION, 1, -1.0, 0.0)
    _steps(robot, 1)
    assert _mode(robot) is Mode.PATROLLING
    assert robot.state.linear_mps >= 0


# --- 5 s of silence -----------------------------------------------------------------------------


@pytest.mark.parametrize("ordered", [True, False])
def test_the_session_ends_after_5_s_of_silence_and_the_robot_waits(ordered: bool) -> None:
    robot = _driven_robot()
    if ordered:
        robot.drive(SESSION, 1, 1.0, 0.0)
    _steps(robot, 99)
    assert _mode(robot) is Mode.MANUAL
    _steps(robot, 1)
    assert _mode(robot) is Mode.WAITING
    assert _ended(robot) == (SESSION, EndReason.NO_ORDERS)


@pytest.mark.parametrize("battery_pct", [100.0, LOW_BATTERY_PCT / 2])
def test_a_waiting_robot_never_moves_by_itself(battery_pct: float) -> None:
    robot = _waiting_robot()
    robot.state.battery_pct = battery_pct
    _assert_stands_still(robot, 20_000)  # 1000 s
    assert _mode(robot) is Mode.WAITING


def test_the_orders_of_a_session_that_ended_do_not_move_a_waiting_robot() -> None:
    robot = _waiting_robot()
    assert not robot.drive(SESSION, 99, 1.0, 0.0)
    _assert_stands_still(robot, 20)


def test_a_waiting_robot_accepts_a_mission_and_patrols_after_it() -> None:
    robot = _waiting_robot()
    assert robot.start_mission(MISSION, 12.0, 10.0) is None
    assert _mode(robot) is Mode.EXECUTING_MISSION
    for _ in range(400):
        robot.step(DT_S)
    assert robot.mission is None
    assert _mode(robot) is Mode.PATROLLING


def test_a_waiting_robot_with_a_low_battery_refuses_a_mission_but_can_be_driven() -> None:
    robot = _waiting_robot()
    robot.state.battery_pct = LOW_BATTERY_PCT / 2
    assert robot.start_mission(MISSION, 20.0, 10.0) is Refusal.LOW_BATTERY
    assert _mode(robot) is Mode.WAITING
    assert robot.start_manual(OTHER_SESSION) is None
    assert robot.drive(OTHER_SESSION, 1, 0.5, 0.0)
    _steps(robot, 1)
    assert _speeds(robot) == (0.5, 0.0)


# --- taking and releasing control ---------------------------------------------------------------


def test_the_robot_patrols_again_when_control_is_released() -> None:
    robot = _driven_robot()
    robot.drive(SESSION, 1, -1.0, 0.0)
    _steps(robot, 2)
    assert robot.end_manual(SESSION) is None
    assert _ended(robot) == (SESSION, EndReason.RELEASED)
    assert not robot.drive(SESSION, 2, -1.0, 0.0)
    _steps(robot, 20)
    assert _mode(robot) is Mode.PATROLLING
    assert robot.state.linear_mps > 0


def test_a_released_robot_with_a_low_battery_goes_to_its_dock() -> None:
    robot = _driven_robot()
    robot.state.battery_pct = LOW_BATTERY_PCT
    _steps(robot, 10)
    assert _mode(robot) is Mode.MANUAL  # the driver decides
    robot.end_manual(SESSION)
    _steps(robot, 1)
    assert _mode(robot) is Mode.RETURNING_TO_DOCK


def test_only_the_current_session_can_be_released() -> None:
    robot = _robot()
    assert robot.end_manual(SESSION) is Refusal.UNKNOWN_SESSION
    robot.start_manual(SESSION)
    assert robot.end_manual(OTHER_SESSION) is Refusal.UNKNOWN_SESSION
    assert _mode(robot) is Mode.MANUAL
    robot = _waiting_robot()
    assert robot.end_manual(SESSION) is Refusal.UNKNOWN_SESSION
    assert _mode(robot) is Mode.WAITING


def test_a_new_session_replaces_the_current_one_at_speed_0() -> None:
    robot = _driven_robot()
    robot.drive(SESSION, 50, 1.0, 0.5)
    _steps(robot, 2)
    assert robot.start_manual(OTHER_SESSION) is None
    assert robot.last_driving is not None
    assert robot.last_driving.session_id == SESSION
    assert robot.last_driving.end_reason is EndReason.REPLACED
    assert not robot.drive(SESSION, 51, 1.0, 0.0)
    _assert_stands_still(robot, 3)
    assert robot.drive(OTHER_SESSION, 1, 0.4, 0.0)  # its own sequence starts again
    _steps(robot, 1)
    assert _speeds(robot) == (0.4, 0.0)


def test_starting_the_current_session_again_does_not_restart_it() -> None:
    robot = _driven_robot()
    robot.drive(SESSION, 5, 0.5, 0.0)
    session = _session(robot)
    assert robot.start_manual(SESSION) is None
    assert robot.driving is session
    assert not robot.drive(SESSION, 5, 0.5, 0.0)  # an old order is still a replay


@pytest.mark.parametrize("mode", [Mode.CHARGING, Mode.RETURNING_TO_DOCK])
def test_control_is_refused_while_charging_or_returning(mode: Mode) -> None:
    robot = _robot()
    robot.state.mode = mode
    assert robot.start_manual(SESSION) is Refusal.CHARGING_OR_RETURNING
    assert _mode(robot) is mode


def test_control_is_refused_on_a_mission() -> None:
    robot = _robot()
    robot.start_mission(MISSION, 20.0, 10.0)
    assert robot.start_manual(SESSION) is Refusal.ANOTHER_MISSION_ACTIVE
    assert _mode(robot) is Mode.EXECUTING_MISSION
    assert robot.driving is None


def test_a_mission_is_refused_while_someone_drives() -> None:
    robot = _driven_robot()
    assert robot.start_mission(MISSION, 20.0, 10.0) is Refusal.MANUAL_CONTROL_ACTIVE
    robot.state.battery_pct = LOW_BATTERY_PCT
    assert robot.start_mission(MISSION, 20.0, 10.0) is Refusal.MANUAL_CONTROL_ACTIVE
    assert robot.mission is None
    assert _mode(robot) is Mode.MANUAL


# --- emergency stop -----------------------------------------------------------------------------


def test_nothing_of_the_driving_survives_an_emergency_stop_and_its_reset() -> None:
    robot = _driven_robot()
    robot.drive(SESSION, 1, -1.0, 0.5)
    _steps(robot, 2)
    robot.emergency_stop()
    assert _speeds(robot) == (0.0, 0.0)
    assert _ended(robot) == (SESSION, EndReason.EMERGENCY_STOP)
    for sequence in range(2, 12):  # the key is still held down
        assert not robot.drive(SESSION, sequence, -1.0, 0.5)
        _assert_stands_still(robot, 2)
    assert robot.start_manual(OTHER_SESSION) is Refusal.EMERGENCY_STOP_ACTIVE

    robot.reset_emergency_stop()
    patrol = _robot(*_pose(robot))  # a robot that nobody ever drove, at the same place
    for sequence in range(12, 40):
        assert not robot.drive(SESSION, sequence, -1.0, 0.5)
        _steps(robot, 1)
        _steps(patrol, 1)
        assert _speeds(robot) == _speeds(patrol)
        assert _pose(robot) == _pose(patrol)
    assert _mode(robot) is Mode.PATROLLING


def test_an_emergency_stop_ends_the_wait() -> None:
    robot = _waiting_robot()
    robot.emergency_stop()
    _assert_stands_still(robot, 20)
    robot.reset_emergency_stop()
    _steps(robot, 20)
    assert _mode(robot) is Mode.PATROLLING
    assert robot.state.linear_mps > 0
    assert _ended(robot) == (SESSION, EndReason.NO_ORDERS)


def test_a_reset_without_a_stop_does_not_disturb_the_driver() -> None:
    robot = _driven_robot()
    robot.drive(SESSION, 1, 0.5, 0.0)
    robot.reset_emergency_stop()
    _steps(robot, 1)
    assert _speeds(robot) == (0.5, 0.0)


# --- edge of the warehouse ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "speed_mps", "edge"),
    [
        ((39.9, 10.0, 0.0), 1.0, (40.0, 10.0)),
        ((0.1, 10.0, 0.0), -1.0, (0.0, 10.0)),  # in reverse
        ((10.0, 24.9, math.pi / 2), 1.0, (10.0, 25.0)),
        ((39.95, 24.95, 0.8), 1.0, (40.0, 25.0)),  # in a corner
    ],
)
def test_a_robot_blocked_by_the_edge_reports_speed_0(
    start: tuple[float, float, float], speed_mps: float, edge: tuple[float, float]
) -> None:
    robot = _driven_robot(*start)
    for sequence in range(1, 11):
        robot.drive(SESSION, sequence, speed_mps, 0.0)
        _steps(robot, 1)
    assert _speeds(robot) == (0.0, 0.0)
    assert _pose(robot)[:2] == pytest.approx(edge)
    # It can turn there, and leave.
    robot.drive(SESSION, 11, 0.0, 1.0)
    _steps(robot, 1)
    assert _speeds(robot) == (0.0, 1.0)
    robot.drive(SESSION, 12, -speed_mps, 0.0)
    _steps(robot, 1)
    assert robot.state.linear_mps == -speed_mps


def test_a_robot_that_slides_along_the_edge_reports_its_real_forward_speed() -> None:
    yaw_rad = math.pi / 3
    robot = _driven_robot(40.0, 10.0, yaw_rad)
    robot.drive(SESSION, 1, 1.0, 0.0)
    _steps(robot, 1)
    moved_m = robot.state.y_m - 10.0
    assert robot.state.x_m == 40.0
    assert robot.state.linear_mps == pytest.approx(moved_m * math.sin(yaw_rad) / DT_S)
    assert 0 < robot.state.linear_mps < 1.0

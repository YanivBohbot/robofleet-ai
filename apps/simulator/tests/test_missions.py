"""Robot tests: "go to this point" missions and the simulated emergency stop."""

import math
from uuid import UUID

import numpy as np
import pytest

from robofleet_simulator.robot import (
    ARRIVAL_RADIUS_M,
    LOW_BATTERY_PCT,
    RESUME_BATTERY_PCT,
    FailureReason,
    Mission,
    MissionStatus,
    Mode,
    Robot,
)
from robofleet_simulator.safety_controller import MAX_ANGULAR_RADPS, MAX_LINEAR_MPS, Refusal
from robofleet_simulator.scenario import Pose, RobotSpec

DT_S = 0.05
FIRST = UUID("019b0000-0000-7000-8000-000000000001")
SECOND = UUID("019b0000-0000-7000-8000-000000000002")
DOCK = (1.0, 1.0)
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
        dock=DOCK,
        bounds=(40.0, 25.0),
        ambient_c=22.0,
        rng=np.random.Generator(np.random.PCG64(1)),
    )


def _charging_robot(battery_pct: float = 50.0) -> Robot:
    robot = _robot(*DOCK)
    robot.state.mode = Mode.CHARGING
    robot.state.battery_pct = battery_pct
    return robot


def _steps(robot: Robot, count: int) -> None:
    for _ in range(count):
        robot.step(DT_S)


def _mode(robot: Robot) -> Mode:
    # A function call, so mypy does not assume the mode is still the last one asserted.
    return robot.state.mode


def _active(robot: Robot) -> Mission:
    assert robot.mission is not None
    return robot.mission


def _last(robot: Robot) -> Mission:
    assert robot.last_mission is not None
    return robot.last_mission


def _run_until_the_mission_ends(robot: Robot, max_steps: int = 2400) -> None:
    for _ in range(max_steps):
        if robot.mission is None:
            return
        robot.step(DT_S)
    pytest.fail(f"the mission did not end in {max_steps * DT_S:.0f} s")


def _distance_to(robot: Robot, x_m: float, y_m: float) -> float:
    return math.hypot(robot.state.x_m - x_m, robot.state.y_m - y_m)


# --- missions -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("x_m", "y_m"), [(20.0, 10.0), (2.0, 10.0), (0.0, 0.0), (40.0, 25.0), (10.0, 10.5)]
)
@pytest.mark.parametrize("yaw_rad", [0.0, 1.6, 3.1])
def test_a_mission_drives_the_robot_to_the_point(x_m: float, y_m: float, yaw_rad: float) -> None:
    robot = _robot(yaw_rad=yaw_rad)
    assert robot.start_mission(FIRST, x_m, y_m) is None
    _steps(robot, 5)
    assert _mode(robot) is Mode.EXECUTING_MISSION  # also with a full battery

    _run_until_the_mission_ends(robot)
    # The step that notices the arrival also takes one patrol step.
    assert _distance_to(robot, x_m, y_m) <= ARRIVAL_RADIUS_M + MAX_LINEAR_MPS * DT_S
    last = _last(robot)
    assert (last.mission_id, last.status, last.failure_reason) == (
        FIRST,
        MissionStatus.COMPLETED,
        None,
    )
    assert last.progress_percent == 100.0


def test_the_robot_resumes_its_patrol_after_a_mission() -> None:
    robot = _robot()
    robot.start_mission(FIRST, 12.0, 10.0)
    _run_until_the_mission_ends(robot)
    before = _distance_to(robot, *PATROL_POINT)
    _steps(robot, 100)
    assert _mode(robot) is Mode.PATROLLING
    assert _distance_to(robot, *PATROL_POINT) < before


def test_a_mission_to_the_current_position_completes_at_once() -> None:
    robot = _robot()
    assert robot.start_mission(FIRST, 10.0, 10.0) is None
    _steps(robot, 1)
    assert _last(robot).status is MissionStatus.COMPLETED


def test_progress_goes_from_0_to_100_and_never_decreases() -> None:
    robot = _robot(yaw_rad=3.1)
    robot.start_mission(FIRST, 20.0, 15.0)
    values = [_active(robot).progress_percent]
    while robot.mission is not None:
        values.append(robot.mission.progress_percent)
        robot.step(DT_S)
    values.append(_last(robot).progress_percent)
    assert values[0] == 0.0
    assert values[-1] == 100.0
    assert values == sorted(values)
    assert any(40.0 < value < 60.0 for value in values)


def test_progress_does_not_decrease_when_the_robot_is_moved_away() -> None:
    robot = _robot()
    robot.start_mission(FIRST, 20.0, 10.0)
    _steps(robot, 100)
    reached = _active(robot).progress_percent
    assert reached > 10.0
    robot.state.x_m = 5.0  # farther than the start
    _steps(robot, 5)
    assert _active(robot).progress_percent == reached


def test_the_same_mission_sent_again_is_accepted_and_not_restarted() -> None:
    robot = _robot()
    robot.start_mission(FIRST, 20.0, 10.0)
    _steps(robot, 100)
    mission = _active(robot)
    progress = mission.progress_percent
    assert robot.start_mission(FIRST, 20.0, 10.0) is None
    assert robot.mission is mission
    assert mission.progress_percent == progress > 0.0


def test_the_same_mission_id_with_another_point_is_refused() -> None:
    robot = _robot()
    robot.start_mission(FIRST, 20.0, 10.0)
    assert robot.start_mission(FIRST, 5.0, 5.0) is Refusal.ANOTHER_MISSION_ACTIVE
    assert _active(robot).target == (20.0, 10.0)


def test_a_second_mission_is_refused_while_one_is_active() -> None:
    robot = _robot()
    robot.start_mission(FIRST, 20.0, 10.0)
    assert robot.start_mission(SECOND, 5.0, 5.0) is Refusal.ANOTHER_MISSION_ACTIVE
    assert _active(robot).mission_id == FIRST


@pytest.mark.parametrize("bad", [-1.0, 41.0, math.nan, math.inf])
def test_a_point_outside_the_warehouse_changes_nothing(bad: float) -> None:
    robot = _robot()
    assert robot.start_mission(FIRST, bad, 10.0) is Refusal.OUTSIDE_WAREHOUSE
    assert robot.mission is None
    assert robot.last_mission is None
    assert _mode(robot) is Mode.PATROLLING


@pytest.mark.parametrize("mode", [Mode.CHARGING, Mode.RETURNING_TO_DOCK])
def test_a_mission_is_refused_while_charging_or_returning(mode: Mode) -> None:
    robot = _robot()
    robot.state.mode = mode
    assert robot.start_mission(FIRST, 20.0, 10.0) is Refusal.CHARGING_OR_RETURNING


def test_a_mission_is_refused_with_a_low_battery() -> None:
    robot = _robot()
    robot.state.battery_pct = LOW_BATTERY_PCT
    assert robot.start_mission(FIRST, 20.0, 10.0) is Refusal.LOW_BATTERY


def test_cancel_ends_the_mission_and_the_robot_patrols() -> None:
    robot = _robot()
    robot.start_mission(FIRST, 20.0, 10.0)
    _steps(robot, 20)
    assert robot.cancel_mission(FIRST) is None
    assert robot.mission is None
    assert _last(robot).status is MissionStatus.CANCELLED
    assert _last(robot).failure_reason is None
    _steps(robot, 1)
    assert _mode(robot) is Mode.PATROLLING


def test_cancel_of_an_unknown_mission_is_refused() -> None:
    robot = _robot()
    assert robot.cancel_mission(FIRST) is Refusal.UNKNOWN_MISSION
    robot.start_mission(FIRST, 20.0, 10.0)
    assert robot.cancel_mission(SECOND) is Refusal.UNKNOWN_MISSION
    assert _active(robot).mission_id == FIRST


def test_a_low_battery_fails_the_mission_and_sends_the_robot_to_its_dock() -> None:
    robot = _robot(3.0, 1.0)
    robot.start_mission(FIRST, 20.0, 10.0)
    _steps(robot, 5)
    robot.state.battery_pct = LOW_BATTERY_PCT
    _steps(robot, 1)
    assert _last(robot).status is MissionStatus.FAILED
    assert _last(robot).failure_reason is FailureReason.LOW_BATTERY
    assert _mode(robot) is Mode.RETURNING_TO_DOCK
    _steps(robot, 400)
    assert _mode(robot) is Mode.CHARGING


def test_a_robot_that_arrives_with_a_low_battery_has_completed_its_mission() -> None:
    robot = _robot()
    robot.start_mission(FIRST, 10.1, 10.0)
    robot.state.battery_pct = LOW_BATTERY_PCT
    _steps(robot, 1)
    assert _last(robot).status is MissionStatus.COMPLETED
    assert _mode(robot) is Mode.RETURNING_TO_DOCK


# --- emergency stop -----------------------------------------------------------------------------


def _assert_stands_still(robot: Robot, steps: int = 100) -> None:
    before = (robot.state.x_m, robot.state.y_m, robot.state.yaw_rad)
    for _ in range(steps):
        robot.step(DT_S)
        assert (robot.state.linear_mps, robot.state.angular_radps) == (0.0, 0.0)
    assert (robot.state.x_m, robot.state.y_m, robot.state.yaw_rad) == before


@pytest.mark.parametrize("mode", [Mode.PATROLLING, Mode.RETURNING_TO_DOCK, Mode.CHARGING])
def test_the_stop_holds_in_every_mode_and_the_reset_gives_the_mode_back(mode: Mode) -> None:
    robot = _robot()
    robot.state.mode = mode
    robot.state.battery_pct = 50.0  # not enough to leave the dock
    _steps(robot, 20)
    robot.emergency_stop()
    _assert_stands_still(robot)
    robot.reset_emergency_stop()
    _steps(robot, 1)
    assert _mode(robot) is mode


def test_the_stop_fails_the_active_mission_at_once() -> None:
    robot = _robot()
    robot.start_mission(FIRST, 20.0, 10.0)
    _steps(robot, 40)
    assert robot.state.linear_mps > 0.0
    robot.emergency_stop()
    assert robot.mission is None
    assert _last(robot).status is MissionStatus.FAILED
    assert _last(robot).failure_reason is FailureReason.EMERGENCY_STOP
    _assert_stands_still(robot)


def test_the_old_mission_does_not_resume_after_the_reset() -> None:
    robot = _robot()
    robot.start_mission(FIRST, 2.0, 10.0)
    _steps(robot, 40)
    robot.emergency_stop()
    _steps(robot, 10)
    robot.reset_emergency_stop()
    before = _distance_to(robot, *PATROL_POINT)
    _steps(robot, 200)
    assert robot.mission is None
    assert _mode(robot) is Mode.PATROLLING
    assert _distance_to(robot, *PATROL_POINT) < before


def test_repeating_the_stop_keeps_the_first_outcome() -> None:
    robot = _robot()
    robot.start_mission(FIRST, 20.0, 10.0)
    robot.emergency_stop()
    outcome = robot.last_mission
    robot.emergency_stop()
    assert robot.last_mission is outcome
    _assert_stands_still(robot, steps=5)


def test_a_reset_without_a_stop_does_not_disturb_a_mission() -> None:
    robot = _robot()
    robot.start_mission(FIRST, 20.0, 10.0)
    robot.reset_emergency_stop()
    _steps(robot, 5)
    assert _active(robot).mission_id == FIRST


def test_a_mission_is_refused_during_the_stop_and_accepted_after_the_reset() -> None:
    robot = _robot()
    robot.emergency_stop()
    assert robot.start_mission(FIRST, 20.0, 10.0) is Refusal.EMERGENCY_STOP_ACTIVE
    robot.reset_emergency_stop()
    assert robot.start_mission(FIRST, 20.0, 10.0) is None


def test_a_battery_that_gets_low_during_the_stop_sends_the_robot_to_its_dock() -> None:
    robot = _robot()
    robot.state.battery_pct = LOW_BATTERY_PCT + 0.01
    robot.emergency_stop()
    _assert_stands_still(robot)
    assert robot.state.battery_pct <= LOW_BATTERY_PCT
    robot.reset_emergency_stop()
    _steps(robot, 1)
    assert _mode(robot) is Mode.RETURNING_TO_DOCK


def test_a_stopped_robot_on_its_dock_keeps_charging_without_leaving() -> None:
    robot = _charging_robot(battery_pct=RESUME_BATTERY_PCT - 0.1)
    robot.emergency_stop()
    _assert_stands_still(robot)
    assert robot.state.battery_pct > RESUME_BATTERY_PCT  # charged enough to patrol, but stopped
    assert _mode(robot) is Mode.CHARGING
    robot.reset_emergency_stop()
    _steps(robot, 1)
    assert _mode(robot) is Mode.PATROLLING


@pytest.mark.parametrize("yaw_rad", [0.0, 2.0, -3.0])
def test_every_mission_speed_stays_within_the_limits(yaw_rad: float) -> None:
    robot = _robot(yaw_rad=yaw_rad)
    robot.start_mission(FIRST, 35.0, 2.0)
    while robot.mission is not None:
        robot.step(DT_S)
        assert abs(robot.state.linear_mps) <= MAX_LINEAR_MPS
        assert abs(robot.state.angular_radps) <= MAX_ANGULAR_RADPS

"""What the command channel says about manual driving (ADR-0027): `driving_state` messages for the
backend, and a log line when the watchdog halts a robot.

It only reports. The robot stops by itself (safety_controller.py), also when nobody listens.
"""

from collections.abc import Callable, Iterable
from typing import Any

from .events import pose, velocity
from .logs import get_logger
from .manual_driving import DrivingSession, DrivingState
from .robot import Robot

STATE_PERIOD_MS = 100

_log = get_logger("driving")


class DrivingReports:
    def __init__(
        self,
        *,
        send: Callable[[str, dict[str, Any]], None],
        monotonic_s: Callable[[], float],
        dt_ms: int,
    ) -> None:
        self._send = send
        self._monotonic_s = monotonic_s
        self._steps_per_state = max(1, round(STATE_PERIOD_MS / dt_ms))
        self._steps = 0
        # The session and the real time of the last accepted order of each robot, until it halts.
        self._last_orders: dict[str, tuple[DrivingSession, float]] = {}
        self._reported_ends: dict[str, DrivingSession] = {}

    def order_accepted(self, robot: Robot) -> None:
        if robot.driving is not None:
            self._last_orders[robot.robot_id] = (robot.driving, self._monotonic_s())

    def log_halts(self) -> None:
        """One line per halt, with the real time since the last order: it measures the stop."""
        for robot_id, (session, accepted_s) in list(self._last_orders.items()):
            if session.state is DrivingState.DRIVING:
                continue
            del self._last_orders[robot_id]
            if session.state is DrivingState.HALTED:
                fields = {
                    "robot_id": robot_id,
                    "session_id": str(session.session_id),
                    "last_sequence": session.last_sequence,
                    "silence_s": round(self._monotonic_s() - accepted_s, 3),
                }
                _log.warning("no valid driving order, robot halted", extra={"fields": fields})

    def send_ends(self, robots: Iterable[Robot]) -> None:
        """One last ENDED per session. A session that ended during a cut is told after it."""
        for robot in robots:
            ended = robot.last_driving
            if ended is not None and ended is not self._reported_ends.get(robot.robot_id):
                self._reported_ends[robot.robot_id] = ended
                self._send("driving_state", _driving_state(robot, ended))

    def send_states(self, robots: Iterable[Robot]) -> None:
        """Called after each step. Sends the state of each driven robot 10 times per second."""
        self._steps += 1
        if self._steps % self._steps_per_state != 0:
            return
        for robot in robots:
            if robot.driving is not None:
                self._send("driving_state", _driving_state(robot, robot.driving))


def _driving_state(robot: Robot, session: DrivingSession) -> dict[str, Any]:
    return {
        "robot_id": robot.robot_id,
        "session_id": str(session.session_id),
        "state": session.state,
        "end_reason": session.end_reason,
        "last_sequence": session.last_sequence,
        "pose": pose(robot),
        "velocity": velocity(robot),
    }

"""One simulated robot: kinematics, waypoint following, missions, manual driving, battery and
thermal models (ADR-0009). Every motion goes through its local safety controller
(safety_controller.py, ADR-0008).

Conventions (REP-103/105): SI units, pose (x_m, y_m, yaw_rad) in the `map` frame, yaw
counter-clockwise in [-pi, pi], velocity in the body frame (base_link).

These are simple, explainable models, not physics: enough to produce plausible, deterministic
telemetry that a fleet platform can be built and tested against.
"""

import math
from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID

import numpy as np

from .manual_driving import DrivingSession, EndReason
from .safety_controller import MAX_LINEAR_MPS, Refusal, SafetyController
from .scenario import Point, RobotSpec

# Controller gains (sim-amr-v1).
HEADING_GAIN = 2.5
ARRIVAL_RADIUS_M = 0.3
SLOWDOWN_RADIUS_M = 1.5

# Battery (% per second). A full charge lasts about 40 min of driving, so a long run sees docking.
IDLE_DRAIN_PCT_S = 0.005
MOTION_DRAIN_PCT_S_PER_MPS = 0.03
CHARGE_RATE_PCT_S = 0.25
LOW_BATTERY_PCT = 20.0
RESUME_BATTERY_PCT = 95.0

# Thermal: first-order lag toward ambient + load.
THERMAL_TIME_CONSTANT_S = 120.0
HEAT_PER_MPS_C = 12.0
CHARGING_HEAT_C = 6.0


class Mode(StrEnum):
    PATROLLING = "PATROLLING"
    EXECUTING_MISSION = "EXECUTING_MISSION"
    RETURNING_TO_DOCK = "RETURNING_TO_DOCK"
    CHARGING = "CHARGING"
    MANUAL = "MANUAL"  # someone drives it by hand
    WAITING = "WAITING"  # its driver was lost: it stands still until someone acts


class MissionStatus(StrEnum):
    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class FailureReason(StrEnum):
    EMERGENCY_STOP = "emergency_stop"
    LOW_BATTERY = "low_battery"


@dataclass
class Mission:
    """Go to one point of the warehouse."""

    mission_id: UUID
    target: Point
    start_distance_m: float
    progress_percent: float = 0.0
    status: MissionStatus = MissionStatus.ACTIVE
    failure_reason: FailureReason | None = None


def wrap_angle(angle_rad: float) -> float:
    """Wrap to [-pi, pi]."""
    return math.atan2(math.sin(angle_rad), math.cos(angle_rad))


@dataclass
class RobotState:
    x_m: float
    y_m: float
    yaw_rad: float
    linear_mps: float = 0.0
    angular_radps: float = 0.0
    acceleration_mps2: float = 0.0
    battery_pct: float = 100.0
    temperature_c: float = 22.0
    mode: Mode = Mode.PATROLLING
    route_index: int = 0


@dataclass
class Robot:
    spec: RobotSpec
    waypoints: dict[str, Point]
    dock: Point
    bounds: tuple[float, float]
    ambient_c: float
    rng: np.random.Generator
    state: RobotState = field(init=False)
    safety: SafetyController = field(init=False)
    mission: Mission | None = field(init=False, default=None)
    last_mission: Mission | None = field(init=False, default=None)
    driving: DrivingSession | None = field(init=False, default=None)
    last_driving: DrivingSession | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        self.safety = SafetyController(width_m=self.bounds[0], height_m=self.bounds[1])
        start = self.spec.start
        self.state = RobotState(
            x_m=start.x_m, y_m=start.y_m, yaw_rad=start.yaw_rad, temperature_c=self.ambient_c
        )

    @property
    def robot_id(self) -> str:
        return self.spec.robot_id

    @property
    def target(self) -> Point:
        if self.mission is not None:
            return self.mission.target
        if self.state.mode is Mode.PATROLLING:
            return self.waypoints[self.spec.route[self.state.route_index]]
        return self.dock

    @property
    def battery_low(self) -> bool:
        return self.state.battery_pct <= LOW_BATTERY_PCT

    @property
    def _is_docking(self) -> bool:
        return self.state.mode in (Mode.RETURNING_TO_DOCK, Mode.CHARGING)

    def start_mission(self, mission_id: UUID, x_m: float, y_m: float) -> Refusal | None:
        """Drive to a point. Returns why the mission is refused, or None when it is accepted."""
        target = (x_m, y_m)
        if self._is_active(mission_id) and self.target == target:
            return None  # sent twice: already on its way, do not restart
        refusal = self.safety.check_mission(
            x_m,
            y_m,
            docking=self._is_docking,
            battery_low=self.battery_low,
            mission_active=self.mission is not None,
            manual_active=self.driving is not None,
        )
        if refusal is None:
            self.mission = Mission(mission_id, target, start_distance_m=self._distance_to(target))
            self.state.mode = Mode.EXECUTING_MISSION
        return refusal

    def cancel_mission(self, mission_id: UUID) -> Refusal | None:
        """Give up the active mission. Returns a refusal when this mission is not active."""
        if not self._is_active(mission_id):
            return Refusal.UNKNOWN_MISSION
        self._end_mission(MissionStatus.CANCELLED)
        return None

    def start_manual(self, session_id: UUID) -> Refusal | None:
        """Let someone drive the robot by hand. It stands still until the first order.

        A new session replaces the current one: the backend decides who may do that.
        """
        if self._is_driven_by(session_id):
            return None  # sent twice: do not restart, or old orders could be replayed
        refusal = self.safety.check_manual(
            docking=self._is_docking, mission_active=self.mission is not None
        )
        if refusal is None:
            self._end_driving(EndReason.REPLACED)
            self.driving = DrivingSession(session_id)
            self.state.mode = Mode.MANUAL
            self._stand_still()
        return refusal

    def drive(
        self, session_id: UUID, sequence: int, linear_mps: float, angular_radps: float
    ) -> bool:
        """One motion order. Returns False when it is ignored: then the silence goes on."""
        session = self.driving
        if session is None or session.session_id != session_id:
            return False
        if sequence <= session.last_sequence:
            return False
        if not self.safety.allows_manual_speed(linear_mps, angular_radps):
            return False
        session.accept(sequence, linear_mps, angular_radps)
        return True

    def end_manual(self, session_id: UUID) -> Refusal | None:
        """The driver gives the robot back: it patrols again, or goes to its dock."""
        if not self._is_driven_by(session_id):
            return Refusal.UNKNOWN_SESSION
        self._end_driving(EndReason.RELEASED)
        self.state.mode = Mode.PATROLLING
        return None

    def emergency_stop(self) -> None:
        """Stand still from the next step until the reset. The active mission fails at once, and
        so does manual driving: after the reset the robot patrols."""
        self.safety.trigger_emergency_stop()
        self._end_mission(MissionStatus.FAILED, FailureReason.EMERGENCY_STOP)
        self._end_driving(EndReason.EMERGENCY_STOP)
        if self.state.mode in (Mode.MANUAL, Mode.WAITING):
            self.state.mode = Mode.PATROLLING

    def reset_emergency_stop(self) -> None:
        """Allow motion again. A failed mission stays failed."""
        self.safety.reset_emergency_stop()

    def step(self, dt_s: float) -> None:
        """Advance the robot by one fixed step."""
        s = self.state
        # A stopped robot makes no decision: it keeps its mode until the reset.
        if not self.safety.emergency_stopped:
            self._update_mode(dt_s)
        linear, angular = self.safety.limit_speed(*self._wanted_speed())

        # Unicycle kinematics, explicit Euler. The robot never leaves the warehouse.
        free_x_m = s.x_m + linear * math.cos(s.yaw_rad) * dt_s
        free_y_m = s.y_m + linear * math.sin(s.yaw_rad) * dt_s
        x_m = min(max(free_x_m, 0.0), self.bounds[0])
        y_m = min(max(free_y_m, 0.0), self.bounds[1])
        if s.mode is Mode.MANUAL and (x_m, y_m) != (free_x_m, free_y_m):
            # Held back by the edge: tell the driver the real forward speed, 0 when blocked.
            forward_m = (x_m - s.x_m) * math.cos(s.yaw_rad) + (y_m - s.y_m) * math.sin(s.yaw_rad)
            linear = forward_m / dt_s
        s.acceleration_mps2 = (linear - s.linear_mps) / dt_s
        s.linear_mps, s.angular_radps = linear, angular
        s.x_m, s.y_m = x_m, y_m
        s.yaw_rad = wrap_angle(s.yaw_rad + angular * dt_s)

        # Battery.
        if s.mode is Mode.CHARGING:
            s.battery_pct = min(100.0, s.battery_pct + CHARGE_RATE_PCT_S * dt_s)
        else:
            drain = IDLE_DRAIN_PCT_S + MOTION_DRAIN_PCT_S_PER_MPS * abs(linear)
            s.battery_pct = max(0.0, s.battery_pct - drain * dt_s)

        # Thermal: dT/dt = (T_target - T) / tau.
        load = HEAT_PER_MPS_C * abs(linear) + (CHARGING_HEAT_C if s.mode is Mode.CHARGING else 0.0)
        target_c = self.ambient_c + load
        s.temperature_c += (target_c - s.temperature_c) * dt_s / THERMAL_TIME_CONSTANT_S

    def _wanted_speed(self) -> tuple[float, float]:
        """What the robot wants to do in this step. The safety controller limits it."""
        if self.driving is not None:
            return self.driving.wanted_speed
        if self.state.mode in (Mode.CHARGING, Mode.WAITING):
            return 0.0, 0.0
        return self._follow(self.target)

    def _update_mode(self, dt_s: float) -> None:
        s = self.state
        if self.driving is not None:
            self.driving.watchdog.advance(dt_s)
            if self.driving.watchdog.gives_up:
                self._end_driving(EndReason.NO_ORDERS)
                s.mode = Mode.WAITING
        # First, because a mission that ends gives the mode back to the patrol below.
        if self.mission is not None:
            self._update_mission(self.mission)
        if s.mode is Mode.PATROLLING:
            if self.battery_low:
                s.mode = Mode.RETURNING_TO_DOCK
            elif self._distance_to(self.target) <= ARRIVAL_RADIUS_M:
                s.route_index = (s.route_index + 1) % len(self.spec.route)
        elif s.mode is Mode.RETURNING_TO_DOCK:
            if self._distance_to(self.dock) <= ARRIVAL_RADIUS_M:
                s.mode = Mode.CHARGING
        elif s.mode is Mode.CHARGING and s.battery_pct >= RESUME_BATTERY_PCT:
            s.mode = Mode.PATROLLING

    def _update_mission(self, mission: Mission) -> None:
        remaining_m = self._distance_to(mission.target)
        if remaining_m <= ARRIVAL_RADIUS_M:
            mission.progress_percent = 100.0
            self._end_mission(MissionStatus.COMPLETED)
        elif self.battery_low:
            self._end_mission(MissionStatus.FAILED, FailureReason.LOW_BATTERY)
        else:
            covered = 1 - remaining_m / mission.start_distance_m
            mission.progress_percent = max(mission.progress_percent, 100 * covered)

    def _end_mission(self, status: MissionStatus, reason: FailureReason | None = None) -> None:
        if self.mission is None:
            return
        self.mission.status = status
        self.mission.failure_reason = reason
        self.last_mission, self.mission = self.mission, None
        self.state.mode = Mode.PATROLLING

    def _end_driving(self, reason: EndReason) -> None:
        """End the session, if there is one. The caller sets the next mode."""
        if self.driving is None:
            return
        self.driving.end_reason = reason
        self.last_driving, self.driving = self.driving, None
        self._stand_still()

    def _stand_still(self) -> None:
        self.state.linear_mps = self.state.angular_radps = 0.0

    def _is_driven_by(self, session_id: UUID) -> bool:
        return self.driving is not None and self.driving.session_id == session_id

    def _is_active(self, mission_id: UUID) -> bool:
        return self.mission is not None and self.mission.mission_id == mission_id

    def _distance_to(self, point: Point) -> float:
        return math.hypot(point[0] - self.state.x_m, point[1] - self.state.y_m)

    def _follow(self, point: Point) -> tuple[float, float]:
        """Proportional heading controller: turn toward the target, slow down when misaligned."""
        s = self.state
        bearing = math.atan2(point[1] - s.y_m, point[0] - s.x_m)
        error = wrap_angle(bearing - s.yaw_rad)
        angular = HEADING_GAIN * error  # limited by the safety controller
        distance = self._distance_to(point)
        speed = MAX_LINEAR_MPS * min(1.0, distance / SLOWDOWN_RADIUS_M)
        linear = speed * max(0.0, math.cos(error))
        return linear, angular

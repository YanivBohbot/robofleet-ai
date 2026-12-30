"""Local safety controller of one simulated robot (ADR-0008, ADR-0027).

It owns the emergency stop, the speed limit of every motion, the decision to accept a mission or a
driver, and the watchdog that stops a robot driven by hand when the orders stop.
It does no I/O and reads no clock, so it works without Kafka, the backend or the network.

This is a simulated stop, not certified functional safety.
"""

import math
from dataclasses import dataclass
from enum import StrEnum

# Motion limits (sim-amr-v1).
MAX_LINEAR_MPS = 1.2
MAX_ANGULAR_RADPS = 1.5

# Limits of an order when someone drives the robot by hand.
MAX_MANUAL_LINEAR_MPS = 1.0
MAX_MANUAL_ANGULAR_RADPS = 1.5

# Silence since the last accepted order, in simulated time.
STOP_AFTER_SILENCE_S = 0.3
GIVE_UP_AFTER_SILENCE_S = 5.0
# The silence is a sum of floats: 6 steps of 0.05 s may give a little more than 0.3.
TIME_TOLERANCE_S = 1e-6


class Refusal(StrEnum):
    """Why the robot refused a command."""

    OUTSIDE_WAREHOUSE = "outside_warehouse"
    EMERGENCY_STOP_ACTIVE = "emergency_stop_active"
    LOW_BATTERY = "low_battery"
    CHARGING_OR_RETURNING = "charging_or_returning"
    ANOTHER_MISSION_ACTIVE = "another_mission_active"
    UNKNOWN_MISSION = "unknown_mission"
    MANUAL_CONTROL_ACTIVE = "manual_control_active"
    UNKNOWN_SESSION = "unknown_session"


@dataclass
class Watchdog:
    """Counts the silence of a driver. Time is the sum of the simulation steps, never a clock."""

    silence_s: float = 0.0

    def restart(self) -> None:
        """An order was accepted."""
        self.silence_s = 0.0

    def advance(self, dt_s: float) -> None:
        """Called at each step, before the motion of this step."""
        self.silence_s += dt_s

    @property
    def must_stop(self) -> bool:
        return self.silence_s > STOP_AFTER_SILENCE_S + TIME_TOLERANCE_S

    @property
    def gives_up(self) -> bool:
        return self.silence_s >= GIVE_UP_AFTER_SILENCE_S - TIME_TOLERANCE_S


@dataclass
class SafetyController:
    width_m: float
    height_m: float
    emergency_stopped: bool = False

    def trigger_emergency_stop(self) -> None:
        self.emergency_stopped = True

    def reset_emergency_stop(self) -> None:
        self.emergency_stopped = False

    def limit_speed(self, linear_mps: float, angular_radps: float) -> tuple[float, float]:
        """The speeds the robot may really use. Every motion goes through here."""
        # When in doubt, stop: min() and max() would turn NaN into full speed.
        is_valid = math.isfinite(linear_mps) and math.isfinite(angular_radps)
        if self.emergency_stopped or not is_valid:
            return 0.0, 0.0
        linear = max(-MAX_LINEAR_MPS, min(MAX_LINEAR_MPS, linear_mps))
        angular = max(-MAX_ANGULAR_RADPS, min(MAX_ANGULAR_RADPS, angular_radps))
        return linear, angular

    def allows_manual_speed(self, linear_mps: float, angular_radps: float) -> bool:
        """False for an order that is too fast. NaN fails every comparison, so it is refused too."""
        return (
            abs(linear_mps) <= MAX_MANUAL_LINEAR_MPS
            and abs(angular_radps) <= MAX_MANUAL_ANGULAR_RADPS
        )

    def check_manual(self, *, docking: bool, mission_active: bool) -> Refusal | None:
        """Why nobody may drive the robot by hand now, or None.

        A low battery is not a reason: driving is the only way to free a waiting robot then.
        """
        if self.emergency_stopped:
            return Refusal.EMERGENCY_STOP_ACTIVE
        if docking:
            return Refusal.CHARGING_OR_RETURNING
        if mission_active:
            return Refusal.ANOTHER_MISSION_ACTIVE
        return None

    def check_mission(
        self,
        x_m: float,
        y_m: float,
        *,
        docking: bool,
        battery_low: bool,
        mission_active: bool,
        manual_active: bool,
    ) -> Refusal | None:
        """Why a new mission to this point is refused, or None when it is accepted."""
        if self.emergency_stopped:
            return Refusal.EMERGENCY_STOP_ACTIVE
        # NaN fails every comparison, so it is refused here too.
        if not (0 <= x_m <= self.width_m and 0 <= y_m <= self.height_m):
            return Refusal.OUTSIDE_WAREHOUSE
        if manual_active:
            return Refusal.MANUAL_CONTROL_ACTIVE
        # Before the battery: a robot returning to its dock always has a low battery.
        if docking:
            return Refusal.CHARGING_OR_RETURNING
        if battery_low:
            return Refusal.LOW_BATTERY
        if mission_active:
            return Refusal.ANOTHER_MISSION_ACTIVE
        return None

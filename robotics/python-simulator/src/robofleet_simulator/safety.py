"""Local safety controller of one simulated robot (ADR-0008).

It owns the emergency stop, the speed limit of every motion and the decision to accept a mission.
It does no I/O and reads no clock, so it works without Kafka, the backend or the network.

This is a simulated stop, not certified functional safety.
"""

import math
from dataclasses import dataclass
from enum import StrEnum

# Motion limits (sim-amr-v1).
MAX_LINEAR_MPS = 1.2
MAX_ANGULAR_RADPS = 1.5


class Refusal(StrEnum):
    """Why the robot refused a command."""

    OUTSIDE_WAREHOUSE = "outside_warehouse"
    EMERGENCY_STOP_ACTIVE = "emergency_stop_active"
    LOW_BATTERY = "low_battery"
    CHARGING_OR_RETURNING = "charging_or_returning"
    ANOTHER_MISSION_ACTIVE = "another_mission_active"
    UNKNOWN_MISSION = "unknown_mission"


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

    def check_mission(
        self, x_m: float, y_m: float, *, docking: bool, battery_low: bool, mission_active: bool
    ) -> Refusal | None:
        """Why a new mission to this point is refused, or None when it is accepted."""
        if self.emergency_stopped:
            return Refusal.EMERGENCY_STOP_ACTIVE
        # NaN fails every comparison, so it is refused here too.
        if not (0 <= x_m <= self.width_m and 0 <= y_m <= self.height_m):
            return Refusal.OUTSIDE_WAREHOUSE
        # Before the battery: a robot returning to its dock always has a low battery.
        if docking:
            return Refusal.CHARGING_OR_RETURNING
        if battery_low:
            return Refusal.LOW_BATTERY
        if mission_active:
            return Refusal.ANOTHER_MISSION_ACTIVE
        return None

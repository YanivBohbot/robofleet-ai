"""One manual driving session of a robot (ADR-0027): which orders it accepts, and its state.

Like safety_controller.py, it does no I/O and reads no clock.
"""

from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID

from .safety_controller import Watchdog


class DrivingState(StrEnum):
    DRIVING = "DRIVING"
    HALTED = "HALTED"  # silent for too long: the robot stopped, but the session goes on
    ENDED = "ENDED"


class EndReason(StrEnum):
    RELEASED = "released"
    EMERGENCY_STOP = "emergency_stop"
    NO_ORDERS = "no_orders"
    REPLACED = "replaced"


@dataclass
class DrivingSession:
    session_id: UUID
    last_sequence: int = 0
    linear_mps: float = 0.0
    angular_radps: float = 0.0
    watchdog: Watchdog = field(default_factory=Watchdog)
    end_reason: EndReason | None = None

    @property
    def state(self) -> DrivingState:
        if self.end_reason is not None:
            return DrivingState.ENDED
        return DrivingState.HALTED if self.watchdog.must_stop else DrivingState.DRIVING

    @property
    def wanted_speed(self) -> tuple[float, float]:
        """The speeds of the last accepted order, or 0 after too much silence."""
        if self.state is not DrivingState.DRIVING:
            return 0.0, 0.0
        return self.linear_mps, self.angular_radps

    def accept(self, sequence: int, linear_mps: float, angular_radps: float) -> None:
        self.last_sequence = sequence
        self.linear_mps, self.angular_radps = linear_mps, angular_radps
        self.watchdog.restart()

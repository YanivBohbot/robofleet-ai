"""Simulation clock (ADR-0009).

All simulator time comes from here, never from the wall clock. Time advances in fixed integer
steps of `dt_ms`, so `now_ms` is exact (no float drift) and two runs with the same scenario see
exactly the same instants.
"""

import asyncio
from dataclasses import dataclass, field


@dataclass
class SimClock:
    """Fixed-step clock.

    `real_time_factor` paces the run against the event loop's monotonic clock: 1.0 is real time,
    2.0 twice as fast, and 0.0 means as fast as possible (tests). Pacing never changes the
    simulated instants, only how long the run takes.
    """

    dt_ms: int = 50
    real_time_factor: float = 0.0
    step_index: int = 0
    _start_monotonic_s: float | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.dt_ms <= 0:
            raise ValueError("dt_ms must be positive")
        if self.real_time_factor < 0:
            raise ValueError("real_time_factor must be >= 0")

    @property
    def now_ms(self) -> int:
        return self.step_index * self.dt_ms

    @property
    def now_s(self) -> float:
        return self.now_ms / 1000

    @property
    def dt_s(self) -> float:
        return self.dt_ms / 1000

    async def tick(self) -> None:
        """Advance one step, then wait until that instant is due in real time (if paced)."""
        self.step_index += 1
        if self.real_time_factor == 0:
            # Still yield, so other tasks (e.g. a Kafka poll loop) get to run.
            await asyncio.sleep(0)
            return
        loop = asyncio.get_running_loop()
        if self._start_monotonic_s is None:
            self._start_monotonic_s = loop.time() - self.now_s / self.real_time_factor
        due = self._start_monotonic_s + self.now_s / self.real_time_factor
        await asyncio.sleep(max(0.0, due - loop.time()))

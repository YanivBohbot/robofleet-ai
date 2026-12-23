"""Liveness domain (Phase 2 step H5, ADR-0012, ADR-0022): decide which robots are STALE or OFFLINE,
on EVENT time. Pure logic: no I/O, no clock of its own (the caller passes a monotonic `now`).

- **Watermark:** the newest `occurred_at` (epoch ms) of the records this instance processed, in the
  newest producer boot epoch seen. Global per instance (MVP, ADR-0022): one value for every owned
  partition, which is right only while one instance owns the robots it judges (D6).
- **Boot epoch (ADR-0018):** a restarted simulator replays its scenario clock from 2026-01-01, so
  its event times go BACKWARDS. When a record carries a boot epoch newer than any seen so far, the
  watermark is RESET to that record's event time and the lag gate is re-armed. A record of an older
  epoch (the previous run, still in flight on another partition) never moves the watermark: its
  later event times would push it back up and make the new run's robots look silent. The first
  epoch an instance ever sees only initialises the watermark (it is not a restart). Robots not yet
  seen in the new epoch keep their old, higher `last_seen` score and look fresh (a negative age)
  until their first heartbeat of the new epoch (the live-update script drops the old score then).
  This fits the simulator, where every robot shares one epoch and one clock; real robots with their
  own epochs and clocks (Phase 6) need a per-robot rule (ADR-0022).
- **Owned partitions (D6):** only robots seen on a partition this instance owns are judged. The
  robot -> partition map is built from the consumed records (the `last_seen` ZSET has no
  partition) and loses a partition's robots when it is revoked or lost.
- **Lag gate:** no judgement unless the consumer is caught up. The gate is ARMED on an assignment
  and on a boot-epoch reset, and only a poll that reports the consumer caught up clears it; on top
  of that, each judgement needs the latest measured poll to be caught up. So a restart, a
  rebalance or a backlog after a store stall is read to its end before anyone is judged: read one
  partition at a time, a backlog would race the global watermark ahead of the other partitions.
- **Wall-clock fallback** for "every robot went silent" (the watermark stops): once caught up, the
  monotonic time since the watermark last advanced, or since the consumer last lagged, whichever is
  later, is ADDED to the watermark once it reaches `fallback_after_s`. It never compares a wall
  clock with `occurred_at` (the simulated clock starts on 2026-01-01). Time spent lagging never
  counts: after a long store outage the backlog, not the silence, explains the frozen watermark.
  Nor does time the loop spent NOT reading (`note_stall`: a store backoff, a slow batch or round),
  which also closes the gate until the next caught-up poll (security review M2).
- **Thresholds:** a robot is STALE when watermark - last_seen >= `stale_after_s`, OFFLINE when it is
  >= `offline_after_s`. Only forward moves are proposed here (the store's compare-and-set script
  refuses anything else); a heartbeat sets ONLINE again in the live-update script.
"""

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from robofleet_contracts.common_v1_schema import ConnectivityState

PartitionKey = tuple[str, int]
"""(topic, partition)."""


@dataclass(frozen=True)
class LivenessSettings:
    """`LIVENESS_STALE_AFTER_S`, `LIVENESS_OFFLINE_AFTER_S`, `LIVENESS_FALLBACK_AFTER_S`."""

    stale_after_s: float = 3.0
    offline_after_s: float = 10.0
    # How long the watermark must stand still (once caught up) before the wall-clock fallback adds
    # the elapsed time. 0: at once. Set long in the fast scenario tests, so the end of a
    # --real-time-factor 0 run does not mark the fleet OFFLINE (phase-2-plan.md E5).
    fallback_after_s: float = 0.0

    def __post_init__(self) -> None:
        values = (self.stale_after_s, self.offline_after_s, self.fallback_after_s)
        if not all(math.isfinite(value) for value in values):
            raise ValueError("liveness thresholds must be finite numbers")
        if not 0 < self.stale_after_s < self.offline_after_s:
            raise ValueError("liveness thresholds need 0 < stale_after_s < offline_after_s")
        if self.fallback_after_s < 0:
            raise ValueError("liveness fallback_after_s must not be negative")

    @property
    def stale_after_ms(self) -> int:
        return round(self.stale_after_s * 1000)

    @property
    def offline_after_ms(self) -> int:
        return round(self.offline_after_s * 1000)


@dataclass(frozen=True)
class Transition:
    """A forward connectivity move to try: `robot_id` was last heard at `last_seen_ms` (its ZSET
    score, which the compare-and-set script checks again) and is `age_ms` behind the effective
    watermark, of which `fallback_ms` comes from the wall-clock fallback."""

    robot_id: str
    last_seen_ms: int
    target: ConnectivityState
    watermark_ms: int
    age_ms: int
    fallback_ms: int


class LivenessTracker:
    """The watermark, the lag gate and the robot -> partition map of one worker instance."""

    def __init__(self, settings: LivenessSettings) -> None:
        self.settings = settings
        self._epoch: int | None = None
        self._watermark_ms: int | None = None
        # Monotonic time from which the fallback counts: the last advance of the watermark, or the
        # last poll that found the consumer lagging, whichever is later.
        self._anchor: float = 0.0
        self._armed = True
        self._caught_up = False
        self._owned: set[PartitionKey] = set()
        self._robots: dict[str, PartitionKey] = {}

    # --- inputs --------------------------------------------------------------------------------

    def assign(self, partitions: Iterable[PartitionKey]) -> None:
        self._owned.update(partitions)
        self._armed = True

    def revoke(self, partitions: Iterable[PartitionKey]) -> None:
        """Revoked or lost: the robots last seen on them are no longer this instance's to judge."""
        gone = set(partitions)
        self._owned.difference_update(gone)
        for robot_id in [r for r, p in self._robots.items() if p in gone]:
            del self._robots[robot_id]

    def note_poll(self, *, caught_up: bool, now: float) -> None:
        """The lag measured right after a poll. Call it BEFORE the poll's records are observed: a
        boot-epoch reset found in them then waits for the NEXT caught-up poll."""
        self._caught_up = caught_up
        if caught_up:
            self._armed = False
        else:
            self._anchor = now

    def note_stall(self, now: float) -> None:
        """The loop stopped reading for a while (a store backoff, a slow batch, a slow round): the
        consumer is no longer known to be caught up, and that time must never count for the
        fallback. Closes the gate until the next poll that reports the consumer caught up, and
        restarts the fallback's count from `now`. It never touches the arming: after a boot-epoch
        reset the gate still waits for the NEXT caught-up poll (security review M2 of H5)."""
        self._caught_up = False
        self._anchor = now

    def observe(
        self,
        robot_id: str,
        partition: PartitionKey,
        boot_epoch: int,
        occurred_at_ms: int,
        now: float,
    ) -> bool:
        """A record that reached the live write. Returns True when it reset the watermark (a newer
        boot epoch)."""
        self._robots[robot_id] = partition
        if self._epoch is None or self._watermark_ms is None:
            self._epoch, self._watermark_ms, self._anchor = boot_epoch, occurred_at_ms, now
            return False
        if boot_epoch < self._epoch:
            return False
        if boot_epoch > self._epoch:
            self._epoch, self._watermark_ms, self._anchor = boot_epoch, occurred_at_ms, now
            self._armed = True
            return True
        if occurred_at_ms > self._watermark_ms:
            self._watermark_ms, self._anchor = occurred_at_ms, now
        return False

    # --- state ---------------------------------------------------------------------------------

    @property
    def watermark_ms(self) -> int | None:
        return self._watermark_ms

    @property
    def boot_epoch(self) -> int | None:
        return self._epoch

    @property
    def armed(self) -> bool:
        return self._armed

    @property
    def gate_open(self) -> bool:
        return not self._armed and self._caught_up and self._watermark_ms is not None

    def effective_watermark(self, now: float) -> tuple[int, int] | None:
        """(watermark + fallback, fallback) in ms, or None while the gate is closed."""
        if not self.gate_open or self._watermark_ms is None:
            return None
        elapsed_s = max(0.0, now - self._anchor)
        fallback_ms = (
            math.floor(elapsed_s * 1000) if elapsed_s >= self.settings.fallback_after_s else 0
        )
        return self._watermark_ms + fallback_ms, fallback_ms

    def candidate_bound(self, now: float) -> int | None:
        """The highest `last_seen` score that can be STALE now (for ZRANGEBYSCORE), or None."""
        effective = self.effective_watermark(now)
        return None if effective is None else effective[0] - self.settings.stale_after_ms

    def judge(self, candidates: Sequence[tuple[str, int]], now: float) -> list[Transition]:
        """The forward moves for (robot_id, last_seen score) pairs read from `live:v1:last_seen`.
        Robots not seen on an owned partition are skipped (another instance judges them)."""
        effective = self.effective_watermark(now)
        if effective is None:
            return []
        watermark_ms, fallback_ms = effective
        transitions: list[Transition] = []
        for robot_id, last_seen_ms in candidates:
            partition = self._robots.get(robot_id)
            if partition is None or partition not in self._owned:
                continue
            age_ms = watermark_ms - last_seen_ms
            if age_ms >= self.settings.offline_after_ms:
                target = ConnectivityState.OFFLINE
            elif age_ms >= self.settings.stale_after_ms:
                target = ConnectivityState.STALE
            else:
                continue
            transitions.append(
                Transition(robot_id, last_seen_ms, target, watermark_ms, age_ms, fallback_ms)
            )
        return transitions

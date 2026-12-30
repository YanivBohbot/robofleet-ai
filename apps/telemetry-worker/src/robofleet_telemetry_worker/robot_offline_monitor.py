"""Marks the silent robots STALE, then OFFLINE. The rules are in `robot_offline_rules.py`.

Liveness monitor (H5, ADR-0022): `LivenessMonitor` judges, after each complete batch and on its own
cadence, which robots are STALE or OFFLINE on EVENT time (`LivenessTracker`: the
watermark, the boot-epoch reset, the lag gate, the owned-partition rule, the wall-clock fallback).
The lag is measured right after the poll; the judgement runs after the batch's side effects and
after the commit. It is skipped after a batch that ended early (stop, rewind, backoff): its
records are not all applied. Its errors never reach the DLQ: a Redis outage or a refused read
skips the round (one warning per outage), a refused robot hash skips that robot, and a store that
refuses every call (`StoreFatalError`) stops the worker (exit 1). A lasting outage still halts the
worker through the next batch's live writes (the retry budget of `worker_options.py`).
"""

import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime

from robofleet_contracts.common_v1_schema import ConnectivityState

from .external_systems import (
    ConnectivityResult,
    ConsumedRecord,
    LivenessStore,
    PartitionKey,
    StoreRejectedError,
    StoreUnavailableError,
)
from .live_state_update import LiveUpdate
from .logs import get_logger
from .record_processor import shorten
from .robot_offline_rules import LivenessTracker

Clock = Callable[[], datetime]

_log = get_logger("worker")


def _utc_now() -> datetime:
    return datetime.now(UTC)


class LivenessMonitor:
    """Phase 2 step H5 (ADR-0012, ADR-0022): moves a silent robot's `connectivity` forward to
    STALE, then OFFLINE, in its live hash, judged on event time by the `LivenessTracker`.

    It runs in the worker's loop, after a batch's side effects (and after an empty poll, so the
    wall-clock fallback can fire while the stream is silent), at most every `interval_s`. One round:
    `ZRANGEBYSCORE live:v1:last_seen -inf <effective watermark - stale>`, then one compare-and-set
    script per robot to move (owned partitions only): the state changes only if the robot's score
    is still the one judged, so a heartbeat applied meanwhile always wins, and it never moves back
    (STALE/OFFLINE -> ONLINE stays the heartbeat script's job).

    Errors: the same classes as the live write, but no record is involved, so nothing ever goes to
    the DLQ. Unavailable (connection, timeout, a transient reply): the round is skipped with one
    warning until it works again; the state is derived and the next round redoes it, and a lasting
    outage halts the worker through the next batch's live writes, as before (bounded backoff, then
    exit 1). WRONGTYPE: that robot's hash (or the whole round, for the ZSET) is skipped and logged,
    once per (robot, reason) until that robot moves or the error clears.
    StoreFatalError (NOPERM, a script bug): propagates, the worker exits 1.

    Stalls (security review M2): an iteration of the loop that waited a backoff or took
    `stall_after_s` or more, from the end of the poll to the end of the round, was not reading the
    stream. It is reported with `note_stall`: the gate closes until the next caught-up poll and the
    fallback restarts its count, so a store backoff, a slow batch or a slow round never looks like
    silence. A round stops trying moves after `round_budget_s` (the rest waits for the next round),
    which bounds it to one read, the budget and one call in flight.
    """

    def __init__(
        self,
        tracker: LivenessTracker,
        store: LivenessStore,
        *,
        clock: Clock = _utc_now,
        interval_s: float = 0.5,
        stall_after_s: float = 1.0,
        round_budget_s: float = 2.0,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.tracker = tracker
        self._store = store
        self._clock = clock
        self._interval_s = interval_s
        self.stall_after_s = stall_after_s
        self._round_budget_s = round_budget_s
        self._monotonic = monotonic
        self._last_measure: float | None = None
        self._failing: str | None = None  # the error class of the failure being reported
        # Robots whose hash refused the compare-and-set, with the reason already logged (L2).
        self._refused: dict[str, str] = {}
        self.checks = 0  # rounds run with the gate open
        self.stalls = 0  # iterations reported as stalls (the gate closed, the fallback restarted)
        self.transitions: Counter[ConnectivityState] = Counter()  # moves confirmed by Redis
        # The effective watermark of the last round that COMPLETED (every move tried): what the
        # integration tests wait for before reading the hashes.
        self.last_watermark_ms: int | None = None

    def due(self, now: float) -> bool:
        return self._last_measure is None or now - self._last_measure >= self._interval_s

    def note_poll(self, *, caught_up: bool, now: float) -> None:
        """The lag measured after a poll, before its records are handled."""
        self._last_measure = now
        was_armed = self.tracker.armed
        self.tracker.note_poll(caught_up=caught_up, now=now)
        if was_armed and not self.tracker.armed:
            _log.info(
                "liveness gate open: consumer caught up",
                extra={"fields": {"watermark_ms": self.tracker.watermark_ms}},
            )

    def note_stall(self, now: float) -> None:
        """The loop was not reading the stream (a backoff, a slow batch or round): see the class
        docstring. Never re-arms or disarms the gate."""
        self.stalls += 1
        self.tracker.note_stall(now)

    def assign(self, partitions: list[PartitionKey]) -> None:
        self.tracker.assign(partitions)

    def revoke(self, partitions: list[PartitionKey]) -> None:
        self.tracker.revoke(partitions)

    def observe(self, record: ConsumedRecord, update: LiveUpdate, now: float) -> None:
        previous_epoch, previous_ms = self.tracker.boot_epoch, self.tracker.watermark_ms
        reset = self.tracker.observe(
            update.robot_id,
            (record.topic, record.partition),
            update.boot_epoch,
            update.occurred_at_ms,
            now,
        )
        # WARNING, not INFO (security review M1): one record moves the watermark for the whole
        # fleet, and Kafka has no authentication yet, so a forged epoch or event time shows here.
        if reset:
            _log.warning(
                "newer producer boot epoch: liveness watermark reset, gate re-armed",
                extra={
                    "fields": {
                        "robot_id": update.robot_id,
                        "previous_boot_epoch": previous_epoch,
                        "boot_epoch": update.boot_epoch,
                        "previous_watermark_ms": previous_ms,
                        "watermark_ms": update.occurred_at_ms,
                    }
                },
            )
            return
        current_ms = self.tracker.watermark_ms
        offline_ms = self.tracker.settings.offline_after_ms
        if (
            previous_ms is not None
            and current_ms is not None
            and current_ms - previous_ms > offline_ms
        ):
            _log.warning(
                "liveness watermark jumped forward by more than the OFFLINE threshold",
                extra={
                    "fields": {
                        "robot_id": update.robot_id,
                        "previous_watermark_ms": previous_ms,
                        "watermark_ms": current_ms,
                        "jump_ms": current_ms - previous_ms,
                    }
                },
            )

    async def tick(self, now: float) -> None:
        """One round. Raises StoreFatalError; every other store error skips the round."""
        effective = self.tracker.effective_watermark(now)
        bound = self.tracker.candidate_bound(now)
        if effective is None or bound is None:
            return
        self.checks += 1
        started = self._monotonic()
        try:
            candidates = await self._store.silent_robots(bound)
        except (StoreUnavailableError, StoreRejectedError) as error:
            self._report_failure(error)
            return
        self._recovered()  # the store answered: the next outage gets its own warning
        transitions = self.tracker.judge(candidates, now)
        # A refusal is logged again once that robot moved (no longer judged) or was accepted.
        judged = {transition.robot_id for transition in transitions}
        self._refused = {robot: why for robot, why in self._refused.items() if robot in judged}
        for transition in transitions:
            if self._monotonic() - started >= self._round_budget_s:
                _log.debug("liveness round budget spent: the rest waits for the next round")
                return
            try:
                change = await self._store.set_connectivity(
                    transition.robot_id, transition.last_seen_ms, transition.target, self._clock()
                )
            except StoreUnavailableError as error:
                self._report_failure(error)
                return
            except StoreRejectedError as error:
                if self._refused.get(transition.robot_id) != error.reason:
                    self._refused[transition.robot_id] = error.reason
                    _log.error(
                        "liveness: robot hash refused the connectivity change, skipped",
                        extra={"fields": {"robot_id": transition.robot_id, "error": error.reason}},
                    )
                continue
            self._refused.pop(transition.robot_id, None)
            if change.result is ConnectivityResult.MOVED:
                self.transitions[transition.target] += 1
                _log.info(
                    "robot connectivity changed",
                    extra={
                        "fields": {
                            "robot_id": transition.robot_id,
                            "from": change.previous or "UNKNOWN",
                            "to": transition.target.value,
                            "last_seen_ms": transition.last_seen_ms,
                            "watermark_ms": transition.watermark_ms,
                            "age_ms": transition.age_ms,
                            "fallback_ms": transition.fallback_ms,
                        }
                    },
                )
        self.last_watermark_ms = effective[0]

    def _recovered(self) -> None:
        if self._failing is not None:
            _log.info("liveness check works again", extra={"fields": {"after": self._failing}})
            self._failing = None

    def _report_failure(self, error: StoreUnavailableError | StoreRejectedError) -> None:
        """One warning per outage, not one per round (a round runs every `interval_s`)."""
        kind = type(error).__name__
        if self._failing == kind:
            return
        self._failing = kind
        _log.warning(
            "liveness check skipped: live-state store error",
            extra={"fields": {"error_type": kind, "error": shorten(str(error))}},
        )

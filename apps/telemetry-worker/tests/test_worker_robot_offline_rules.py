"""Liveness domain (Phase 2 step H5): the event-time watermark, the boot-epoch reset, the lag gate,
the owned-partition rule and the wall-clock fallback. Pure logic, a fake monotonic clock (plain
floats passed in), no I/O."""

import pytest

from robofleet_contracts.common_v1_schema import ConnectivityState
from robofleet_telemetry_worker.robot_offline_rules import (
    LivenessSettings,
    LivenessTracker,
    Transition,
)

TOPIC = "robot.telemetry.v1"
P0, P1, P2 = (TOPIC, 0), (TOPIC, 1), (TOPIC, 2)
T0 = 1_767_254_400_000  # 2026-01-01T08:00:00Z, the simulator's scenario epoch, in ms
STALE, OFFLINE = ConnectivityState.STALE, ConnectivityState.OFFLINE


def _tracker(
    *, fallback_after_s: float = 600.0, owned: tuple[tuple[str, int], ...] = (P0, P1, P2)
) -> LivenessTracker:
    tracker = LivenessTracker(
        LivenessSettings(stale_after_s=3, offline_after_s=10, fallback_after_s=fallback_after_s)
    )
    tracker.assign(list(owned))
    return tracker


def _open(tracker: LivenessTracker, now: float = 0.0) -> None:
    """One poll that reports the consumer caught up: clears the arming."""
    tracker.note_poll(caught_up=True, now=now)


def _gate(tracker: LivenessTracker) -> bool:
    """The gate as a call: mypy would narrow a property across two asserts."""
    return tracker.gate_open


def _armed(tracker: LivenessTracker) -> bool:
    return tracker.armed  # a call, for the same reason as _gate


def _targets(transitions: list[Transition]) -> dict[str, ConnectivityState]:
    return {t.robot_id: t.target for t in transitions}


# --- settings ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stale", "offline", "fallback"),
    [(0, 10, 0), (3, 3, 0), (10, 3, 0), (3, 10, -1), (-1, 10, 0)],
)
def test_settings_refuse_inconsistent_thresholds(
    stale: float, offline: float, fallback: float
) -> None:
    with pytest.raises(ValueError, match="liveness"):
        LivenessSettings(stale_after_s=stale, offline_after_s=offline, fallback_after_s=fallback)


def test_settings_defaults_are_the_plan_values() -> None:
    settings = LivenessSettings()
    assert (settings.stale_after_ms, settings.offline_after_ms) == (3_000, 10_000)
    assert settings.fallback_after_s == 0.0


# --- watermark ---------------------------------------------------------------------------------


def test_no_watermark_before_the_first_record() -> None:
    tracker = _tracker()
    _open(tracker)
    assert tracker.watermark_ms is None
    assert tracker.candidate_bound(now=1.0) is None
    assert tracker.judge([("rbt-a", T0)], now=1.0) == []


def test_the_watermark_is_the_newest_event_time_and_never_moves_back_in_one_epoch() -> None:
    tracker = _tracker()
    tracker.observe("rbt-a", P0, boot_epoch=5, occurred_at_ms=T0 + 2_000, now=0.0)
    tracker.observe("rbt-b", P1, boot_epoch=5, occurred_at_ms=T0 + 1_000, now=0.0)  # older
    assert tracker.watermark_ms == T0 + 2_000
    tracker.observe("rbt-b", P1, boot_epoch=5, occurred_at_ms=T0 + 3_500, now=0.0)
    assert tracker.watermark_ms == T0 + 3_500


def test_a_robot_silent_past_the_thresholds_is_judged_stale_then_offline() -> None:
    tracker = _tracker()
    tracker.observe("rbt-a", P0, 5, T0, now=0.0)
    tracker.observe("rbt-b", P1, 5, T0, now=0.0)
    _open(tracker)
    tracker.observe("rbt-b", P1, 5, T0 + 3_000, now=0.1)  # rbt-a silent for exactly 3 s
    assert tracker.candidate_bound(now=0.1) == T0
    candidates = [("rbt-a", T0)]
    assert _targets(tracker.judge(candidates, now=0.1)) == {"rbt-a": STALE}
    tracker.observe("rbt-b", P1, 5, T0 + 9_999, now=0.2)
    assert _targets(tracker.judge(candidates, now=0.2)) == {"rbt-a": STALE}
    tracker.observe("rbt-b", P1, 5, T0 + 10_000, now=0.3)
    [transition] = tracker.judge(candidates, now=0.3)
    assert transition == Transition(
        robot_id="rbt-a",
        last_seen_ms=T0,
        target=OFFLINE,
        watermark_ms=T0 + 10_000,
        age_ms=10_000,
        fallback_ms=0,
    )


def test_a_fresh_robot_is_never_judged() -> None:
    tracker = _tracker()
    tracker.observe("rbt-a", P0, 5, T0 + 2_999, now=0.0)
    tracker.observe("rbt-b", P1, 5, T0 + 5_000, now=0.0)
    _open(tracker)
    assert tracker.judge([("rbt-a", T0 + 2_999), ("rbt-b", T0 + 5_000)], now=0.0) == []


# --- owned partitions (D6) ---------------------------------------------------------------------


def test_only_robots_seen_on_owned_partitions_are_judged() -> None:
    tracker = _tracker(owned=(P0, P1))
    tracker.observe("rbt-a", P0, 5, T0, now=0.0)
    tracker.observe("rbt-b", P1, 5, T0 + 20_000, now=0.0)
    _open(tracker)
    # rbt-z is in the ZSET but was never consumed by this instance: another member owns it.
    assert _targets(tracker.judge([("rbt-a", T0), ("rbt-z", T0)], now=0.0)) == {"rbt-a": OFFLINE}


def test_a_revoked_partition_takes_its_robots_out_of_the_judgement() -> None:
    tracker = _tracker()
    tracker.observe("rbt-a", P0, 5, T0, now=0.0)
    tracker.observe("rbt-b", P1, 5, T0 + 20_000, now=0.0)
    _open(tracker)
    tracker.revoke([P0])
    assert tracker.judge([("rbt-a", T0)], now=0.0) == []


def test_a_robot_follows_the_partition_it_was_last_seen_on() -> None:
    tracker = _tracker()
    tracker.observe("rbt-a", P0, 5, T0, now=0.0)
    tracker.observe("rbt-a", P2, 5, T0 + 1, now=0.0)  # repartitioned
    tracker.observe("rbt-b", P1, 5, T0 + 20_000, now=0.0)
    _open(tracker)
    tracker.revoke([P0])
    assert _targets(tracker.judge([("rbt-a", T0 + 1)], now=0.0)) == {"rbt-a": OFFLINE}


# --- lag gate ----------------------------------------------------------------------------------


def test_no_judgement_until_a_poll_reports_the_consumer_caught_up_after_the_assignment() -> None:
    tracker = _tracker()
    tracker.observe("rbt-a", P0, 5, T0, now=0.0)
    tracker.observe("rbt-b", P1, 5, T0 + 20_000, now=0.0)
    assert not _gate(tracker)
    tracker.note_poll(caught_up=False, now=0.0)
    assert tracker.judge([("rbt-a", T0)], now=0.0) == []
    _open(tracker)
    assert _gate(tracker)
    assert tracker.judge([("rbt-a", T0)], now=0.0) != []


def test_a_new_assignment_re_arms_the_gate() -> None:
    tracker = _tracker()
    tracker.observe("rbt-b", P1, 5, T0 + 20_000, now=0.0)
    tracker.observe("rbt-a", P0, 5, T0, now=0.0)
    _open(tracker)
    tracker.assign([P2])
    assert not _gate(tracker)
    _open(tracker)
    assert _gate(tracker)


def test_the_gate_closes_while_the_consumer_lags_even_after_it_opened() -> None:
    # Not only after a start: a backlog after a store stall, read one partition at a time, would
    # race the global watermark ahead of the other partitions (event-architecture.md §6).
    tracker = _tracker()
    tracker.observe("rbt-a", P0, 5, T0, now=0.0)
    tracker.observe("rbt-b", P1, 5, T0 + 20_000, now=0.0)
    _open(tracker)
    tracker.note_poll(caught_up=False, now=1.0)
    assert not _gate(tracker)
    assert tracker.judge([("rbt-a", T0)], now=1.0) == []
    _open(tracker, now=1.2)
    assert _gate(tracker)


# --- boot epoch --------------------------------------------------------------------------------


def test_the_first_epoch_seen_initialises_the_watermark_without_re_arming() -> None:
    tracker = _tracker()
    _open(tracker)
    tracker.observe("rbt-a", P0, 5, T0, now=0.0)
    assert _gate(tracker)
    assert (tracker.boot_epoch, tracker.watermark_ms) == (5, T0)


def test_a_newer_boot_epoch_resets_the_watermark_back_and_re_arms_the_gate() -> None:
    tracker = _tracker()
    tracker.observe("rbt-a", P0, 5, T0 + 50_000, now=0.0)
    tracker.observe("rbt-b", P1, 5, T0 + 50_000, now=0.0)
    _open(tracker)
    # The simulator restarted: a newer epoch, its scenario clock back at the start.
    assert tracker.observe("rbt-a", P0, 9, T0, now=0.1) is True
    assert (tracker.boot_epoch, tracker.watermark_ms) == (9, T0)
    assert not _gate(tracker)
    _open(tracker, now=0.2)
    # rbt-b has not sent in the new epoch: its old, higher score looks fresh (negative age).
    assert tracker.judge([("rbt-b", T0 + 50_000)], now=0.2) == []


def test_records_of_an_older_epoch_never_move_the_watermark() -> None:
    tracker = _tracker()
    tracker.observe("rbt-a", P0, 9, T0 + 1_000, now=0.0)
    tracker.observe("rbt-b", P1, 9, T0 + 1_000, now=0.0)
    _open(tracker)
    # A record of the previous run still in flight on another partition, with LATER event times.
    assert tracker.observe("rbt-c", P2, 5, T0 + 50_000, now=0.1) is False
    assert (tracker.boot_epoch, tracker.watermark_ms) == (9, T0 + 1_000)
    assert _gate(tracker)
    assert tracker.judge([("rbt-a", T0 + 1_000), ("rbt-b", T0 + 1_000)], now=0.1) == []


# --- wall-clock fallback -----------------------------------------------------------------------


def test_the_fallback_adds_the_monotonic_time_since_the_watermark_last_advanced() -> None:
    tracker = _tracker(fallback_after_s=2.0)
    tracker.observe("rbt-a", P0, 5, T0, now=100.0)  # every robot then goes silent
    _open(tracker, now=100.0)
    assert tracker.judge([("rbt-a", T0)], now=101.9) == []  # 1.9 s < the 2 s delay
    [stale] = tracker.judge([("rbt-a", T0)], now=103.5)
    assert (stale.target, stale.fallback_ms, stale.age_ms) == (STALE, 3_500, 3_500)
    [offline] = tracker.judge([("rbt-a", T0)], now=110.0)
    assert (offline.target, offline.watermark_ms) == (OFFLINE, T0 + 10_000)


def test_the_fallback_restarts_when_the_watermark_advances() -> None:
    tracker = _tracker(fallback_after_s=0.0)
    tracker.observe("rbt-a", P0, 5, T0, now=0.0)
    _open(tracker)
    tracker.observe("rbt-a", P0, 5, T0 + 500, now=2.9)
    assert tracker.judge([("rbt-a", T0 + 500)], now=3.0) == []  # 0.1 s since the advance


def test_the_fallback_never_counts_time_spent_lagging() -> None:
    # A long store outage, then a backlog: the time behind is not silence.
    tracker = _tracker(fallback_after_s=0.0)
    tracker.observe("rbt-a", P0, 5, T0, now=0.0)
    _open(tracker)
    tracker.note_poll(caught_up=False, now=200.0)
    assert tracker.judge([("rbt-a", T0)], now=200.0) == []
    _open(tracker, now=200.5)
    assert tracker.judge([("rbt-a", T0)], now=201.0) == []  # 1 s since the lag, not 201 s
    assert _targets(tracker.judge([("rbt-a", T0)], now=203.0)) == {"rbt-a": STALE}


def test_a_long_fallback_delay_keeps_a_finished_fast_run_online() -> None:
    # The E5 setup: --real-time-factor 0 ends in seconds, then the stream stops.
    tracker = _tracker(fallback_after_s=600.0)
    tracker.observe("rbt-a", P0, 5, T0 + 150_000, now=0.0)
    _open(tracker)
    assert tracker.judge([("rbt-a", T0 + 150_000)], now=599.0) == []


# --- stalls (security review M2) ---------------------------------------------------------------


def test_a_stall_closes_the_gate_and_restarts_the_fallback_count() -> None:
    tracker = _tracker(fallback_after_s=0.0)
    tracker.observe("rbt-a", P0, 5, T0, now=0.0)
    _open(tracker)
    tracker.note_stall(now=12.0)  # 12 s of store backoff, nothing read
    assert not _gate(tracker)
    assert tracker.judge([("rbt-a", T0)], now=12.0) == []
    assert not tracker.armed  # a stall never re-arms
    _open(tracker, now=12.1)  # the next poll reports the consumer caught up
    assert tracker.judge([("rbt-a", T0)], now=12.5) == []  # 0.5 s since the stall, not 12.5 s
    assert _targets(tracker.judge([("rbt-a", T0)], now=15.0)) == {"rbt-a": STALE}


def test_a_stall_neither_disarms_nor_re_arms_the_gate_after_an_epoch_reset() -> None:
    tracker = _tracker()
    tracker.observe("rbt-a", P0, 5, T0 + 50_000, now=0.0)
    _open(tracker)
    assert tracker.observe("rbt-a", P0, 9, T0, now=0.1) is True  # re-armed
    tracker.note_stall(now=0.2)
    assert _armed(tracker)  # still waiting for the NEXT caught-up poll
    _open(tracker, now=0.3)
    assert not _armed(tracker)
    tracker.note_stall(now=0.4)
    assert not _armed(tracker)  # and a stall does not arm it again
    assert not _gate(tracker)  # only closed until the next caught-up poll
    _open(tracker, now=0.5)
    assert _gate(tracker)

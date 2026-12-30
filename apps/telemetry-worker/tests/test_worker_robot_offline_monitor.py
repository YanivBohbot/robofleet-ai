"""The liveness monitor inside the consume loop (Phase 2 step H5), with port fakes and a fake
monotonic clock: STALE then OFFLINE on event time, the compare-and-set race (a fresh heartbeat
wins), the lag gate, the boot-epoch reset, the wall-clock fallback over empty polls, and the
monitor's error handling (never the DLQ)."""

import asyncio
import io
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from worker_fakes import (
    FakeConsumer,
    FakeDeadLetters,
    FakeHistory,
    FakeStore,
    fixed_now,
    heartbeat_event,
    record,
)

from robofleet_contracts.common_v1_schema import ConnectivityState
from robofleet_telemetry_worker.consume_loop import TelemetryWorker
from robofleet_telemetry_worker.external_systems import ConsumedRecord, StoreFatalError
from robofleet_telemetry_worker.logs import configure_logging
from robofleet_telemetry_worker.record_processor import RecordProcessor
from robofleet_telemetry_worker.robot_offline_monitor import LivenessMonitor
from robofleet_telemetry_worker.robot_offline_rules import LivenessSettings, LivenessTracker
from robofleet_telemetry_worker.worker_options import WorkerOptions

EPOCH = datetime(2026, 1, 1, 8, 0, 0, tzinfo=UTC)  # the simulator's scenario epoch
OPTIONS = WorkerOptions(
    commit_every_records=1000,
    commit_interval_s=3600.0,
    retry_initial_delay_s=0.001,
    retry_max_delay_s=0.002,
    retry_max_attempts=3,
    health_interval_s=0.0,
)
T0_MS = 1_767_254_400_000  # EPOCH in Unix ms
STALE, OFFLINE = ConnectivityState.STALE, ConnectivityState.OFFLINE


class Clock:
    """A fake monotonic clock (seconds)."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


class Offsets:
    """Hands out increasing offsets per partition."""

    def __init__(self) -> None:
        self._next: dict[int, int] = {}

    def take(self, partition: int) -> int:
        offset = self._next.get(partition, 0)
        self._next[partition] = offset + 1
        return offset


def _heartbeat(
    offsets: Offsets,
    robot_id: str,
    sequence: int,
    at_s: float,
    *,
    partition: int,
    boot_epoch: int = 5,
) -> ConsumedRecord:
    occurred_at = (EPOCH + timedelta(seconds=at_s)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    value = heartbeat_event(
        robot_id=robot_id,
        sequence=sequence,
        boot_epoch=boot_epoch,
        envelope={"occurred_at": occurred_at, "schema_version": "1.1"},
    )
    return record(value, offsets.take(partition), partition)


def _setup(
    batches: list[list[ConsumedRecord]],
    *,
    fallback_after_s: float = 600.0,
    store: FakeStore | None = None,
    assigned: list[tuple[str, int]] | None = None,
) -> tuple[TelemetryWorker, FakeConsumer, FakeStore, LivenessMonitor, Clock]:
    store = store or FakeStore()
    clock = Clock()
    consumer = FakeConsumer(batches, assigned=assigned)
    monitor = LivenessMonitor(
        LivenessTracker(
            LivenessSettings(stale_after_s=3, offline_after_s=10, fallback_after_s=fallback_after_s)
        ),
        store,
        clock=fixed_now,
        interval_s=0.0,
    )
    worker = TelemetryWorker(
        consumer,
        RecordProcessor(store, clock=fixed_now),
        history=FakeHistory(),
        dead_letters=FakeDeadLetters(),
        stop=asyncio.Event(),
        options=OPTIONS,
        monotonic=clock,
        liveness=monitor,
    )
    return worker, consumer, store, monitor, clock


def _run(worker: TelemetryWorker, consumer: FakeConsumer, polls: int) -> None:
    """Serve `polls` polls (scripted batches, then empty ones), then stop."""

    async def stop() -> None:
        worker.request_stop()

    consumer.before_batch[polls] = stop
    asyncio.run(asyncio.wait_for(worker.run(), timeout=30))


def _states(
    consumer: FakeConsumer, store: FakeStore, robot_id: str, polls: int
) -> list[str | None]:
    """The robot's stored connectivity seen before each poll (after the previous round)."""
    seen: list[str | None] = []
    for index in range(1, polls):

        async def snapshot() -> None:
            seen.append(store.hashes.get(robot_id, {}).get("connectivity"))

        consumer.before_batch[index] = snapshot
    return seen


def test_a_silent_robot_goes_stale_then_offline_then_online_on_event_time() -> None:
    o = Offsets()
    batches = [
        [_heartbeat(o, "rbt-a", 1, 0.0, partition=0), _heartbeat(o, "rbt-b", 1, 0.0, partition=1)],
        [_heartbeat(o, "rbt-b", 2, 2.9, partition=1)],
        [_heartbeat(o, "rbt-b", 3, 3.0, partition=1)],  # rbt-a silent for 3 s of event time
        [_heartbeat(o, "rbt-b", 4, 9.0, partition=1)],
        [_heartbeat(o, "rbt-b", 5, 10.0, partition=1)],  # 10 s
        [_heartbeat(o, "rbt-a", 2, 11.0, partition=0)],  # back
    ]
    worker, consumer, store, monitor, _clock = _setup(batches)
    seen = _states(consumer, store, "rbt-a", 7)
    _run(worker, consumer, 7)
    assert seen == ["ONLINE", "ONLINE", "STALE", "STALE", "OFFLINE", "ONLINE"]
    assert store.hashes["rbt-b"]["connectivity"] == "ONLINE"
    assert monitor.transitions == {STALE: 1, OFFLINE: 1}
    assert monitor.last_watermark_ms == T0_MS + 11_000  # the last completed round
    stats = worker._stats_fields()
    assert (stats["transitions_to_stale"], stats["transitions_to_offline"]) == (1, 1)


def test_a_heartbeat_applied_between_the_read_and_the_compare_and_set_wins() -> None:
    o = Offsets()
    batches = [
        [_heartbeat(o, "rbt-a", 1, 0.0, partition=0), _heartbeat(o, "rbt-b", 1, 0.0, partition=1)],
        [_heartbeat(o, "rbt-b", 2, 20.0, partition=1)],
    ]
    worker, consumer, store, monitor, _clock = _setup(batches)

    def fresh_heartbeat() -> None:
        if len(store.range_calls) != 2:  # the round after batch 1, the one that finds rbt-a
            return
        store.last_seen["rbt-a"] = store.last_seen["rbt-a"] + 20_000  # what the Lua script does
        store.hashes["rbt-a"]["connectivity"] = "ONLINE"

    store.after_silent_robots = fresh_heartbeat
    _run(worker, consumer, 3)
    assert store.connectivity_calls  # the monitor did try, with the score it had read
    assert store.hashes["rbt-a"]["connectivity"] == "ONLINE"
    assert monitor.transitions == {}


def test_offline_never_moves_back_to_stale() -> None:
    o = Offsets()
    batches = [
        [_heartbeat(o, "rbt-a", 1, 0.0, partition=0), _heartbeat(o, "rbt-b", 1, 0.0, partition=1)],
        [_heartbeat(o, "rbt-b", 2, 30.0, partition=1)],
    ]
    store = FakeStore()
    worker, consumer, store, monitor, _clock = _setup(batches, store=store)
    _run(worker, consumer, 3)
    assert store.hashes["rbt-a"]["connectivity"] == "OFFLINE"
    assert monitor.transitions == {OFFLINE: 1}  # straight to OFFLINE: 30 s at once


def test_no_transition_while_the_consumer_lags() -> None:
    o = Offsets()
    batches = [
        [_heartbeat(o, "rbt-a", 1, 0.0, partition=0), _heartbeat(o, "rbt-b", 1, 0.0, partition=1)],
        [_heartbeat(o, "rbt-b", 2, 20.0, partition=1)],  # a backlog: one partition ahead
        [_heartbeat(o, "rbt-a", 2, 20.0, partition=0)],  # the other partition catches up
    ]
    worker, consumer, store, monitor, _clock = _setup(batches)
    consumer.caught_up_script = [False, False, False]  # lag > 0 after each of the 3 batches
    _run(worker, consumer, 5)
    assert monitor.transitions == {}
    assert store.connectivity_calls == []
    assert consumer.lag_checks == 5


def test_a_newer_boot_epoch_with_older_event_times_moves_nobody() -> None:
    # E6b: the simulator restarts; its clock is back at 2026-01-01T08:00:00.
    o = Offsets()
    batches = [
        [
            _heartbeat(o, "rbt-a", 50, 50.0, partition=0),
            _heartbeat(o, "rbt-b", 50, 50.0, partition=1),
        ],
        [_heartbeat(o, "rbt-a", 1, 0.0, partition=0, boot_epoch=9)],
        [_heartbeat(o, "rbt-a", 2, 1.0, partition=0, boot_epoch=9)],  # rbt-b not yet in epoch 9
        [_heartbeat(o, "rbt-b", 1, 1.0, partition=1, boot_epoch=9)],
        [_heartbeat(o, "rbt-a", 3, 2.0, partition=0, boot_epoch=9)],
    ]
    worker, consumer, store, monitor, _clock = _setup(batches)
    _run(worker, consumer, 7)
    assert monitor.tracker.boot_epoch == 9
    assert monitor.transitions == {}
    assert store.hashes["rbt-a"]["connectivity"] == "ONLINE"
    assert store.hashes["rbt-b"]["connectivity"] == "ONLINE"


def test_the_fallback_marks_a_silent_fleet_stale_then_offline_over_empty_polls() -> None:
    o = Offsets()
    batches = [[_heartbeat(o, "rbt-a", 1, 0.0, partition=0)]]
    worker, consumer, store, monitor, clock = _setup(batches, fallback_after_s=0.0)
    seen: list[str | None] = []
    for index in range(1, 13):

        async def tick_clock() -> None:
            seen.append(store.hashes["rbt-a"].get("connectivity"))
            clock.now += 1.0  # one second of silence per (empty) poll

        consumer.before_batch[index] = tick_clock
    _run(worker, consumer, 13)
    # seen[k] follows the round of poll k, judged with k s of silence: STALE at 3 s, OFFLINE at 10.
    assert seen[:3] == ["ONLINE", "ONLINE", "ONLINE"]
    assert seen[3:10] == ["STALE"] * 7
    assert seen[10:] == ["OFFLINE", "OFFLINE"]
    assert monitor.transitions == {STALE: 1, OFFLINE: 1}


def test_a_long_fallback_delay_never_fires_after_a_fast_run() -> None:
    o = Offsets()
    batches = [[_heartbeat(o, "rbt-a", 1, 0.0, partition=0)]]
    worker, consumer, store, monitor, clock = _setup(batches, fallback_after_s=600.0)
    for index in range(1, 20):

        async def tick_clock() -> None:
            clock.now += 30.0

        consumer.before_batch[index] = tick_clock
    _run(worker, consumer, 20)  # 570 s of silence
    assert monitor.transitions == {}
    assert store.hashes["rbt-a"]["connectivity"] == "ONLINE"


def test_a_liveness_store_outage_skips_rounds_with_one_warning_and_no_dlq() -> None:
    o = Offsets()
    batches = [
        [_heartbeat(o, "rbt-a", 1, 0.0, partition=0), _heartbeat(o, "rbt-b", 1, 0.0, partition=1)],
        [_heartbeat(o, "rbt-b", 2, 4.0, partition=1)],
        [],
        [],
        [],
    ]
    worker, consumer, store, monitor, _clock = _setup(batches)
    store.fail_liveness_next = 3
    stream = io.StringIO()
    configure_logging(stream)
    watermarks: list[int | None] = []

    async def note_watermark() -> None:
        watermarks.append(monitor.last_watermark_ms)

    consumer.before_batch[2] = note_watermark  # after the first round that failed
    _run(worker, consumer, 6)
    assert watermarks == [None]  # a failed round is not a completed one
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    warnings = [line for line in lines if line["msg"].startswith("liveness check skipped")]
    assert len(warnings) == 1
    assert any(line["msg"] == "liveness check works again" for line in lines)
    assert store.hashes["rbt-a"]["connectivity"] == "STALE"  # done once Redis answered
    assert worker.dead_letters == 0
    transition = next(line for line in lines if line["msg"] == "robot connectivity changed")
    assert transition["robot_id"] == "rbt-a"
    assert (transition["from"], transition["to"]) == ("ONLINE", "STALE")
    assert transition["correlation_id"] is None or isinstance(transition["correlation_id"], str)
    assert "payload" not in json.dumps(transition)


def test_a_refused_robot_hash_is_skipped_and_the_others_still_move() -> None:
    o = Offsets()
    batches = [
        [
            _heartbeat(o, "rbt-a", 1, 0.0, partition=0),
            _heartbeat(o, "rbt-c", 1, 0.0, partition=2),
            _heartbeat(o, "rbt-b", 1, 0.0, partition=1),
        ],
        [_heartbeat(o, "rbt-b", 2, 4.0, partition=1)],
    ]
    worker, consumer, store, _monitor, _clock = _setup(batches)
    store.reject_connectivity = {"rbt-a"}
    _run(worker, consumer, 3)
    assert store.hashes["rbt-a"]["connectivity"] == "ONLINE"
    assert store.hashes["rbt-c"]["connectivity"] == "STALE"
    assert worker.dead_letters == 0


class _FatalStore(FakeStore):
    async def silent_robots(self, max_last_seen_ms: int) -> list[tuple[str, int]]:
        raise StoreFatalError("NoPermissionError NOPERM: the worker's Redis user lacks a right")


def test_a_store_refusing_the_liveness_read_halts_the_worker() -> None:
    o = Offsets()
    batches = [[_heartbeat(o, "rbt-a", 1, 0.0, partition=0)]]
    worker, consumer, _store, _monitor, _clock = _setup(batches, store=_FatalStore())
    with pytest.raises(StoreFatalError):
        _run(worker, consumer, 3)
    assert consumer.commits == [{("robot.telemetry.v1", 0): 1}]  # what came before is committed


def test_the_monitor_skips_a_round_after_a_batch_that_ended_early() -> None:
    # A stop during the history backoff: the batch is not done, nothing is judged on it.
    o = Offsets()
    batches = [[_heartbeat(o, "rbt-a", 1, 0.0, partition=0)]]
    store = FakeStore()
    worker, _consumer, store, monitor, _clock = _setup(batches, store=store)
    history: Any = worker._history
    history.fail_next = 10

    def stop_now(_documents: Any) -> None:
        worker.request_stop()

    history.on_insert = stop_now
    asyncio.run(asyncio.wait_for(worker.run(), timeout=30))
    assert monitor.checks == 0


@pytest.fixture(autouse=True)
def _quiet_logs() -> Any:
    yield
    configure_logging(level=logging.INFO)


# --- stalls (security review M2): time the loop spent not reading is never silence ------------


def _stall_batches() -> list[list[ConsumedRecord]]:
    # Batch 1 holds one record that does NOT advance the watermark (same event time as batch 0).
    o = Offsets()
    return [
        [_heartbeat(o, "rbt-a", 1, 0.0, partition=0), _heartbeat(o, "rbt-b", 1, 0.0, partition=1)],
        [_heartbeat(o, "rbt-b", 2, 0.0, partition=1)],
        [],
        [],
    ]


def test_a_live_write_backoff_on_a_record_that_keeps_the_watermark_moves_nobody() -> None:
    worker, consumer, store, monitor, clock = _setup(_stall_batches(), fallback_after_s=0.0)
    applied: list[tuple[str, int]] = []

    def slow_failure(update: Any) -> None:
        applied.append((update.robot_id, update.sequence))
        if store.fail_next:
            clock.now += 6.0  # 12 s of Redis BUSY or failover, nothing read meanwhile

    async def fail_batch_one() -> None:
        store.fail_next = 2  # OPTIONS allows 3 attempts: two failures, then the write goes through

    store.on_apply = slow_failure
    consumer.before_batch[1] = fail_batch_one
    _run(worker, consumer, 5)
    assert applied[2:] == [("rbt-b", 2)] * 3  # batch 1's record, tried three times
    assert clock.now == 1_012.0
    assert monitor.transitions == {}
    assert store.connectivity_calls == []
    assert monitor.stalls == 1


def test_a_history_flush_backoff_moves_nobody() -> None:
    worker, consumer, store, monitor, clock = _setup(_stall_batches(), fallback_after_s=0.0)
    history: Any = worker._history

    def slow_insert(_documents: Any) -> None:
        if history.calls >= 2 and history.fail_next:  # batch 1's insert, while it fails
            clock.now += 6.0

    history.on_insert = slow_insert

    async def fail_batch_one() -> None:
        history.fail_next = 2

    consumer.before_batch[1] = fail_batch_one
    _run(worker, consumer, 5)
    assert clock.now == 1_012.0
    assert monitor.transitions == {}
    assert store.connectivity_calls == []


def test_a_slow_but_successful_batch_moves_nobody() -> None:
    worker, consumer, store, monitor, clock = _setup(_stall_batches(), fallback_after_s=0.0)
    history: Any = worker._history

    def slow_insert(_documents: Any) -> None:
        if history.calls == 2:  # batch 1: a 12 s MongoDB flush that succeeds
            clock.now += 12.0

    history.on_insert = slow_insert
    _run(worker, consumer, 5)
    assert history.fail_next == 0
    assert monitor.transitions == {}
    assert store.connectivity_calls == []
    assert monitor.stalls == 1


def test_a_record_that_jumps_the_watermark_past_the_offline_threshold_is_logged() -> None:
    # Security review M1: one record moves the watermark for the whole fleet.
    o = Offsets()
    batches = [
        [_heartbeat(o, "rbt-a", 1, 0.0, partition=0), _heartbeat(o, "rbt-b", 1, 0.0, partition=1)],
        [_heartbeat(o, "rbt-b", 2, 9.0, partition=1)],  # 9 s: under the 10 s threshold
        [_heartbeat(o, "rbt-b", 3, 25.0, partition=1)],  # 16 s at once
        [_heartbeat(o, "rbt-c", 1, 0.0, partition=2, boot_epoch=7)],  # a newer epoch
    ]
    worker, consumer, _store, _monitor, _clock = _setup(batches)
    stream = io.StringIO()
    configure_logging(stream)
    _run(worker, consumer, 5)
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    jumps = [line for line in lines if line["msg"].startswith("liveness watermark jumped")]
    assert [(j["level"], j["robot_id"], j["jump_ms"]) for j in jumps] == [
        ("warning", "rbt-b", 16_000)
    ]
    [reset] = [line for line in lines if line["msg"].startswith("newer producer boot epoch")]
    assert (reset["level"], reset["robot_id"]) == ("warning", "rbt-c")
    assert (reset["previous_boot_epoch"], reset["boot_epoch"]) == (5, 7)


def test_a_refused_robot_hash_is_logged_once_until_it_clears() -> None:
    # Security review L2: not twice a second for ever.
    o = Offsets()
    batches = [
        [_heartbeat(o, "rbt-a", 1, 0.0, partition=0), _heartbeat(o, "rbt-b", 1, 0.0, partition=1)],
        [_heartbeat(o, "rbt-b", 2, 4.0, partition=1)],
        [],
        [],
        [],
    ]
    worker, consumer, store, monitor, _clock = _setup(batches)
    store.reject_connectivity = {"rbt-a"}

    async def clear() -> None:
        store.reject_connectivity = set()

    consumer.before_batch[4] = clear
    stream = io.StringIO()
    configure_logging(stream)
    _run(worker, consumer, 6)
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    refused = [line for line in lines if line["msg"].startswith("liveness: robot hash refused")]
    assert len(refused) == 1  # rounds after polls 1, 2, 3 were all refused
    assert store.hashes["rbt-a"]["connectivity"] == "STALE"  # moved once the error cleared
    assert monitor.transitions == {STALE: 1}


def test_a_second_outage_of_the_same_kind_gets_its_own_warning() -> None:
    o = Offsets()
    batches = [
        [_heartbeat(o, "rbt-a", 1, 0.0, partition=0), _heartbeat(o, "rbt-b", 1, 0.0, partition=1)],
        [],
        [],
        [],
    ]
    worker, consumer, store, _monitor, _clock = _setup(batches)
    store.fail_liveness_next = 1  # the round after poll 0 fails, the one after poll 1 works

    async def fail_again() -> None:
        store.fail_liveness_next = 1  # the round after poll 2 fails again

    consumer.before_batch[2] = fail_again
    stream = io.StringIO()
    configure_logging(stream)
    _run(worker, consumer, 4)
    messages = [json.loads(line)["msg"] for line in stream.getvalue().splitlines()]
    liveness = [m for m in messages if m.startswith("liveness check")]
    assert liveness == [
        "liveness check skipped: live-state store error",
        "liveness check works again",
        "liveness check skipped: live-state store error",
        "liveness check works again",
    ]

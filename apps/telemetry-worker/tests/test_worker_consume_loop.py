"""Application layer: record processing outcomes, and the consume loop's commit discipline.

Ports are faked (worker_fakes.py); the real Redis and Kafka adapters are covered by
test_telemetry_integration.py.
"""

import asyncio
import io
import json
import logging
from pathlib import Path

import pytest
from worker_fakes import (
    EXAMPLES,
    TOPIC,
    FakeConsumer,
    FakeDeadLetters,
    FakeHistory,
    FakeStore,
    fixed_now,
    heartbeat_event,
    record,
    telemetry_event,
)

from robofleet_telemetry_worker.consume_loop import TelemetryWorker
from robofleet_telemetry_worker.external_systems import (
    StoreUnavailableError,
    WorkerFatalError,
    WriteResult,
)
from robofleet_telemetry_worker.live_state_update import LiveUpdate
from robofleet_telemetry_worker.logs import configure_logging
from robofleet_telemetry_worker.record_processor import Outcome, RecordProcessor
from robofleet_telemetry_worker.worker_options import WorkerOptions

FAST = WorkerOptions(
    commit_every_records=1000,
    commit_interval_s=3600.0,
    retry_initial_delay_s=0.001,
    retry_max_delay_s=0.002,
    retry_max_attempts=3,
    health_interval_s=0.0,
)


def _processor(store: FakeStore) -> RecordProcessor:
    return RecordProcessor(store, clock=fixed_now)


def _process(store: FakeStore, value: bytes | None) -> Outcome:
    return asyncio.run(_processor(store).process(record(value, offset=0)))


class FakeHealth:
    def __init__(self) -> None:
        self.beats = 0
        self.cleared = False

    async def beat(self) -> None:
        self.beats += 1

    async def clear(self) -> None:
        self.cleared = True


def _worker(
    consumer: FakeConsumer,
    store: FakeStore,
    stop: asyncio.Event,
    options: WorkerOptions = FAST,
    health: FakeHealth | None = None,
) -> TelemetryWorker:
    return TelemetryWorker(
        consumer,
        _processor(store),
        history=FakeHistory(),
        dead_letters=FakeDeadLetters(),
        stop=stop,
        options=options,
        health=health,
    )


async def _run_until_drained(worker: TelemetryWorker, consumer: FakeConsumer) -> None:
    """Run the worker; request a stop once the scripted batches are exhausted."""
    drained = asyncio.Event()
    consumer.on_empty = drained
    task = asyncio.create_task(worker.run())
    waiter = asyncio.create_task(drained.wait())
    done, _ = await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
    if task not in done:
        worker.request_stop()
    waiter.cancel()
    await task


# --- record processing ---------------------------------------------------------------------------


def test_valid_telemetry_is_applied() -> None:
    store = FakeStore()
    assert _process(store, telemetry_event()) is Outcome.APPLIED
    assert store.hashes["rbt-wh1-003"]["x_m"] == "12.4"


def test_replayed_or_older_sequence_is_stale_and_changes_nothing() -> None:
    store = FakeStore()
    processor = _processor(store)

    async def scenario() -> list[Outcome]:
        return [
            await processor.process(record(telemetry_event(sequence=10), 0)),
            await processor.process(record(telemetry_event(sequence=10), 1)),
            await processor.process(record(heartbeat_event(sequence=9), 2)),
        ]

    assert asyncio.run(scenario()) == [Outcome.APPLIED, Outcome.STALE, Outcome.STALE]
    assert store.hashes["rbt-wh1-003"]["last_sequence"] == "10"
    assert len(store.applied) == 1


def test_telemetry_and_heartbeat_share_one_sequence() -> None:
    store = FakeStore()
    processor = _processor(store)

    async def scenario() -> list[Outcome]:
        return [
            await processor.process(record(telemetry_event(sequence=5), 0)),
            await processor.process(record(heartbeat_event(sequence=6), 1)),
            await processor.process(record(telemetry_event(sequence=6), 2)),
        ]

    assert asyncio.run(scenario()) == [Outcome.APPLIED, Outcome.APPLIED, Outcome.STALE]
    state = store.hashes["rbt-wh1-003"]
    assert state["connectivity"] == "ONLINE"
    assert state["x_m"] == "12.4"  # the heartbeat kept the pose of the telemetry


@pytest.mark.parametrize(
    "value",
    [
        None,
        b"",
        b"not json",
        b"\xff\xfe",
        b"[1, 2]",
        b"{}",
        b'{"event_type": 7}',
        b"[" * 30_000 + b"]" * 30_000,
    ],
    ids=[
        "tombstone",
        "empty",
        "not-json",
        "not-utf8",
        "not-object",
        "no-event-type",
        "bad-type",
        "nested-too-deep",
    ],
)
def test_undecodable_records_are_invalid(value: bytes | None) -> None:
    store = FakeStore()
    assert _process(store, value) is Outcome.INVALID
    assert store.calls == 0


@pytest.mark.parametrize(
    "version",
    ["2.0", "0.9", "1", "one.zero", None, pytest.param("9" * 5000 + ".0", id="5000-digit-major")],
)
def test_unsupported_schema_version_is_invalid(version: str | None) -> None:
    store = FakeStore()
    assert _process(store, telemetry_event(envelope={"schema_version": version})) is Outcome.INVALID
    assert store.calls == 0


def test_newer_minor_version_is_accepted() -> None:
    store = FakeStore()
    assert _process(store, telemetry_event(envelope={"schema_version": "1.7"})) is Outcome.APPLIED


def test_unknown_event_type_is_ignored() -> None:
    store = FakeStore()
    raw = telemetry_event(envelope={"event_type": "robot.status.changed"})
    assert _process(store, raw) is Outcome.IGNORED
    assert store.calls == 0


def test_robot_id_that_differs_from_the_aggregate_id_is_invalid() -> None:
    store = FakeStore()
    raw = telemetry_event(envelope={"aggregate_id": "rbt-other"})
    assert _process(store, raw) is Outcome.INVALID


def test_non_finite_number_is_invalid_not_retried() -> None:
    store = FakeStore()
    raw = telemetry_event().replace(b'"temperature_c":41.2', b'"temperature_c":Infinity')
    assert _process(store, raw) is Outcome.INVALID
    assert store.calls == 0


_INVALID_EVENT_FIXTURES = sorted(
    path
    for path in (EXAMPLES / "invalid").glob("robot.*.json")
    if path.name.startswith(("robot.telemetry.received", "robot.heartbeat.received"))
)


@pytest.mark.parametrize("fixture", _INVALID_EVENT_FIXTURES, ids=lambda p: p.name)
def test_every_invalid_contract_fixture_is_invalid(fixture: Path) -> None:
    store = FakeStore()
    # Every one is rejected, not ignored. The wrong-event-type fixture is a heartbeat body under
    # event_type robot.telemetry.received, so it fails telemetry validation.
    assert _process(store, fixture.read_bytes()) is Outcome.INVALID
    assert store.calls == 0


def test_invalid_record_log_has_the_error_but_not_the_untrusted_payload() -> None:
    stream = io.StringIO()
    configure_logging(stream, level=logging.DEBUG)
    secret = "x" * 5000
    raw = telemetry_event(battery={"percentage": 150.0, "charging": False}, sensor_faults=[secret])

    assert _process(FakeStore(), raw) is Outcome.INVALID

    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    invalid = [line for line in lines if line["msg"] == "invalid record"]
    assert len(invalid) == 1
    entry = invalid[0]
    assert "percentage" in entry["error"]
    assert secret not in stream.getvalue()
    assert len(entry["error"]) <= 1000
    assert (entry["topic"], entry["partition"], entry["offset"]) == (TOPIC, 0, 0)


def test_store_outage_propagates_as_retryable() -> None:
    store = FakeStore()
    store.fail_next = 1
    with pytest.raises(StoreUnavailableError):
        _process(store, telemetry_event())


# --- consume loop: commit only after the store writes --------------------------------------------


def test_offsets_are_committed_after_the_writes_on_shutdown() -> None:
    store = FakeStore()
    consumer = FakeConsumer([[record(telemetry_event(sequence=1), 0), record(b"junk", 1)]])
    stop = asyncio.Event()
    health = FakeHealth()
    worker = _worker(consumer, store, stop, health=health)

    asyncio.run(_run_until_drained(worker, consumer))

    # The invalid record advanced the offset too (once dead-lettered): it must not be replayed.
    assert consumer.commits == [{(TOPIC, 0): 2}]
    assert worker.counts[Outcome.APPLIED] == 1
    assert worker.counts[Outcome.INVALID] == 1
    assert health.beats >= 1
    assert health.cleared


def test_a_store_outage_is_retried_then_applied_and_committed() -> None:
    store = FakeStore()
    store.fail_next = 2  # FAST allows 3 attempts
    consumer = FakeConsumer([[record(telemetry_event(sequence=1), 0)]])
    worker = _worker(consumer, store, asyncio.Event())

    asyncio.run(_run_until_drained(worker, consumer))

    assert store.calls == 3
    assert consumer.commits == [{(TOPIC, 0): 1}]


def test_a_lasting_store_outage_is_fatal_and_never_commits_past_the_failed_record() -> None:
    store = FakeStore()
    consumer = FakeConsumer(
        [[record(telemetry_event(sequence=1), 4), record(telemetry_event(sequence=2), 5)]]
    )
    store.fail_sequences = {2}  # the first record succeeds; then the store goes down for good
    worker = _worker(consumer, store, asyncio.Event())

    with pytest.raises(WorkerFatalError):
        asyncio.run(worker.run())

    # Offset 5 (sequence 2) is never committed: after a restart it is redelivered.
    assert consumer.commits == [{(TOPIC, 0): 5}]
    assert store.calls == 1 + FAST.retry_max_attempts


def test_commits_are_batched_by_record_count() -> None:
    store = FakeStore()
    batches = [[record(telemetry_event(sequence=n), n)] for n in range(5)]
    consumer = FakeConsumer(batches)
    options = WorkerOptions(
        commit_every_records=2,
        commit_interval_s=3600.0,
        retry_initial_delay_s=0.001,
        retry_max_delay_s=0.001,
        retry_max_attempts=1,
        health_interval_s=0.0,
    )
    worker = _worker(consumer, store, asyncio.Event(), options=options)

    asyncio.run(_run_until_drained(worker, consumer))

    assert consumer.commits == [{(TOPIC, 0): 2}, {(TOPIC, 0): 4}, {(TOPIC, 0): 5}]


def test_commits_are_batched_by_time() -> None:
    store = FakeStore()
    consumer = FakeConsumer([[record(telemetry_event(sequence=1), 0)]])
    options = WorkerOptions(
        commit_every_records=1000,
        commit_interval_s=0.0,
        retry_initial_delay_s=0.001,
        retry_max_delay_s=0.001,
        retry_max_attempts=1,
        health_interval_s=0.0,
    )
    worker = _worker(consumer, store, asyncio.Event(), options=options)

    asyncio.run(_run_until_drained(worker, consumer))

    # Committed after the batch (interval elapsed); nothing left for the final commit.
    assert consumer.commits == [{(TOPIC, 0): 1}]


def test_offsets_are_tracked_per_partition() -> None:
    store = FakeStore()
    consumer = FakeConsumer(
        [
            [
                record(telemetry_event(sequence=1), 7, partition=0),
                record(telemetry_event(sequence=1, robot_id="rbt-b"), 3, partition=2),
            ]
        ]
    )
    worker = _worker(consumer, store, asyncio.Event())

    asyncio.run(_run_until_drained(worker, consumer))

    assert consumer.commits == [{(TOPIC, 0): 8, (TOPIC, 2): 4}]


def test_a_failed_commit_is_logged_and_retried_later() -> None:
    store = FakeStore()
    consumer = FakeConsumer([[record(telemetry_event(sequence=1), 0)]])
    consumer.fail_commits = 1
    options = WorkerOptions(
        commit_every_records=1,
        commit_interval_s=3600.0,
        retry_initial_delay_s=0.001,
        retry_max_delay_s=0.001,
        retry_max_attempts=1,
        health_interval_s=0.0,
    )
    worker = _worker(consumer, store, asyncio.Event(), options=options)

    asyncio.run(_run_until_drained(worker, consumer))

    # The batch commit failed; the shutdown commit carries the same offset again.
    assert consumer.commits == [{(TOPIC, 0): 1}]


def test_stop_during_a_store_backoff_exits_without_committing_that_record() -> None:
    store = FakeStore()
    store.fail_next = 100
    consumer = FakeConsumer(
        [[record(telemetry_event(sequence=1), 0)], [record(telemetry_event(sequence=2), 1)]]
    )
    stop = asyncio.Event()
    options = WorkerOptions(
        commit_every_records=1000,
        commit_interval_s=3600.0,
        retry_initial_delay_s=10.0,
        retry_max_delay_s=10.0,
        retry_max_attempts=5,
        health_interval_s=0.0,
    )
    worker = _worker(consumer, store, stop, options=options)

    async def scenario() -> None:
        task = asyncio.create_task(worker.run())
        await asyncio.wait_for(store.called.wait(), timeout=5)
        worker.request_stop()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(scenario())
    assert consumer.commits == []


def test_revoked_partitions_are_committed_before_they_go() -> None:
    store = FakeStore()
    consumer = FakeConsumer(
        [
            [
                record(telemetry_event(sequence=1), 10, partition=0),
                record(telemetry_event(sequence=1, robot_id="rbt-b"), 20, partition=1),
            ]
        ]
    )

    async def revoke() -> None:
        assert consumer.revoke_handler is not None
        await consumer.revoke_handler([(TOPIC, 0)], False)

    consumer.before_batch[1] = revoke
    worker = _worker(consumer, store, asyncio.Event())

    asyncio.run(_run_until_drained(worker, consumer))

    assert consumer.commits == [{(TOPIC, 0): 11}, {(TOPIC, 1): 21}]


def test_lost_partitions_are_dropped_without_a_commit() -> None:
    store = FakeStore()
    consumer = FakeConsumer([[record(telemetry_event(sequence=1), 10, partition=0)]])

    async def lose() -> None:
        assert consumer.revoke_handler is not None
        await consumer.revoke_handler([(TOPIC, 0)], True)

    consumer.before_batch[1] = lose
    worker = _worker(consumer, store, asyncio.Event())

    asyncio.run(_run_until_drained(worker, consumer))

    assert consumer.commits == []


# --- review fixes: batch deadline, owned partitions, poison records, counter reset ---------------


def _options(**overrides: float) -> WorkerOptions:
    values: dict[str, float] = {
        "commit_every_records": 1000,
        "commit_interval_s": 3600.0,
        "retry_initial_delay_s": 0.001,
        "retry_max_delay_s": 0.001,
        "retry_max_attempts": 3,
        "health_interval_s": 0.0,
    }
    values.update(overrides)
    return WorkerOptions(**values)  # type: ignore[arg-type]


def test_a_batch_past_its_deadline_rewinds_the_rest_instead_of_skipping_it() -> None:
    now = [0.0]
    store = FakeStore()

    def slow_write(_update: object) -> None:
        now[0] += 100.0  # every store write takes 100 s (a Redis struggling)

    store.on_apply = slow_write
    batch = [record(telemetry_event(sequence=n), n) for n in range(5)]
    consumer = FakeConsumer([batch])
    worker = TelemetryWorker(
        consumer,
        _processor(store),
        history=FakeHistory(),
        dead_letters=FakeDeadLetters(),
        stop=asyncio.Event(),
        options=_options(batch_deadline_s=150.0),
        monotonic=lambda: now[0],
    )

    asyncio.run(_run_until_drained(worker, consumer))

    # Records 0 and 1 fit in the deadline; the rest is sought back, not dropped.
    assert worker.counts[Outcome.APPLIED] == 2
    assert consumer.rewinds == [{(TOPIC, 0): 2}]
    assert consumer.commits == [{(TOPIC, 0): 2}]


def test_commits_happen_inside_a_long_batch() -> None:
    store = FakeStore()
    consumer = FakeConsumer([[record(telemetry_event(sequence=n), n) for n in range(5)]])
    worker = _worker(consumer, store, asyncio.Event(), options=_options(commit_every_records=2))

    asyncio.run(_run_until_drained(worker, consumer))

    assert consumer.commits == [{(TOPIC, 0): 2}, {(TOPIC, 0): 4}, {(TOPIC, 0): 5}]


def test_records_of_partitions_not_owned_are_skipped_and_never_committed() -> None:
    store = FakeStore()
    consumer = FakeConsumer(
        [
            [
                record(telemetry_event(sequence=1), 0, partition=0),
                record(telemetry_event(sequence=1, robot_id="rbt-b"), 9, partition=1),
            ]
        ],
        assigned=[(TOPIC, 0)],
    )
    worker = _worker(consumer, store, asyncio.Event())

    asyncio.run(_run_until_drained(worker, consumer))

    assert store.calls == 1
    assert consumer.commits == [{(TOPIC, 0): 1}]


def test_revoked_partition_is_no_longer_owned() -> None:
    store = FakeStore()
    consumer = FakeConsumer(
        [
            [record(telemetry_event(sequence=1), 0, partition=0)],
            [record(telemetry_event(sequence=2), 1, partition=0)],  # fetched before the revoke
        ]
    )

    async def revoke() -> None:
        assert consumer.revoke_handler is not None
        await consumer.revoke_handler([(TOPIC, 0)], False)

    consumer.before_batch[1] = revoke
    worker = _worker(consumer, store, asyncio.Event())

    asyncio.run(_run_until_drained(worker, consumer))

    assert worker.owned == frozenset()
    assert store.calls == 1
    assert consumer.commits == [{(TOPIC, 0): 1}]


def test_a_store_rejection_is_dead_lettered_not_retried_and_the_worker_goes_on() -> None:
    stream = io.StringIO()
    configure_logging(stream, level=logging.INFO)
    store = FakeStore()
    store.reject_sequences = {2}
    consumer = FakeConsumer(
        [[record(telemetry_event(sequence=1), 4), record(telemetry_event(sequence=2), 5)]]
    )
    worker = _worker(consumer, store, asyncio.Event())

    asyncio.run(_run_until_drained(worker, consumer))

    assert store.calls == 2  # not retried
    assert consumer.commits == [{(TOPIC, 0): 6}]  # the rejected record is DLQ'd, then committed
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    rejected = [
        line for line in lines if line["msg"] == "live write rejected: record goes to the DLQ"
    ]
    assert len(rejected) == 1
    assert (rejected[0]["partition"], rejected[0]["offset"]) == (0, 5)
    assert rejected[0]["error_type"] == "StoreRejectedError"
    assert "rbt-wh1-003" not in rejected[0]["error"]


def test_an_unexpected_error_halts_with_exit_1_not_the_dlq() -> None:
    class BrokenStore(FakeStore):
        async def apply(self, update: LiveUpdate, event_id: str) -> WriteResult:
            raise TypeError("bug")

    consumer = FakeConsumer([[record(telemetry_event(sequence=1), 0)]])
    worker = _worker(consumer, BrokenStore(), asyncio.Event())

    with pytest.raises(WorkerFatalError, match="unexpected TypeError"):
        asyncio.run(worker.run())
    assert consumer.commits == []


def test_stale_sequence_with_a_newer_event_time_is_logged_as_a_possible_reset() -> None:
    stream = io.StringIO()
    configure_logging(stream, level=logging.INFO)
    store = FakeStore()
    processor = _processor(store)
    later = telemetry_event(sequence=3, envelope={"occurred_at": "2026-12-06T12:00:00Z"})

    async def scenario() -> list[Outcome]:
        return [
            await processor.process(record(telemetry_event(sequence=10), 0)),
            await processor.process(record(telemetry_event(sequence=9), 1)),  # replay: quiet
            await processor.process(record(later, 2)),  # counter reset after a restart
        ]

    assert asyncio.run(scenario()) == [Outcome.APPLIED, Outcome.STALE, Outcome.STALE]
    reset = [
        json.loads(line)
        for line in stream.getvalue().splitlines()
        if "producer counter reset" in json.loads(line)["msg"]
    ]
    assert len(reset) == 1
    assert (reset[0]["level"], reset[0]["offset"], reset[0]["sequence"]) == ("info", 2, 3)


# --- producer boot epoch (ADR-0018) ------------------------------------------------------------

OLD_BOOT, NEW_BOOT = 1_796_981_400_000, 1_796_981_460_000


def _log_lines(stream: io.StringIO, text: str) -> list[dict[str, object]]:
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    return [line for line in lines if text in str(line["msg"])]


def test_a_restarted_producer_wins_at_once_with_a_newer_boot_epoch() -> None:
    stream = io.StringIO()
    configure_logging(stream, level=logging.INFO)
    store = FakeStore()
    processor = _processor(store)

    async def scenario() -> list[Outcome]:
        return [
            await processor.process(record(telemetry_event(boot_epoch=OLD_BOOT, sequence=900), 0)),
            # The producer restarted: its counter is back at 0, under a newer boot epoch.
            await processor.process(record(heartbeat_event(boot_epoch=NEW_BOOT, sequence=0), 1)),
            await processor.process(record(telemetry_event(boot_epoch=NEW_BOOT, sequence=1), 2)),
        ]

    assert asyncio.run(scenario()) == [Outcome.APPLIED, Outcome.APPLIED, Outcome.APPLIED]
    assert store.hashes["rbt-wh1-003"]["last_sequence"] == "1"
    assert store.hashes["rbt-wh1-003"]["last_boot_epoch"] == str(NEW_BOOT)
    restarts = _log_lines(stream, "newer producer boot epoch")
    assert len(restarts) == 1  # once per restart, not per event
    assert (restarts[0]["level"], restarts[0]["offset"], restarts[0]["boot_epoch"]) == (
        "info",
        1,
        NEW_BOOT,
    )


def test_an_old_boot_epoch_replay_is_refused_and_logged_with_its_reason() -> None:
    stream = io.StringIO()
    configure_logging(stream, level=logging.INFO)
    store = FakeStore()
    processor = _processor(store)

    async def scenario() -> list[Outcome]:
        return [
            await processor.process(record(telemetry_event(boot_epoch=NEW_BOOT, sequence=2), 0)),
            # Redelivered from before the restart: a higher sequence, but an older boot epoch.
            await processor.process(record(telemetry_event(boot_epoch=OLD_BOOT, sequence=900), 1)),
        ]

    assert asyncio.run(scenario()) == [Outcome.APPLIED, Outcome.STALE]
    assert store.hashes["rbt-wh1-003"]["last_sequence"] == "2"
    refused = _log_lines(stream, "older producer boot epoch")
    assert len(refused) == 1
    assert (refused[0]["level"], refused[0]["boot_epoch"], refused[0]["sequence"]) == (
        "info",
        OLD_BOOT,
        900,
    )


def test_events_without_a_boot_epoch_keep_the_plain_sequence_guard() -> None:
    store = FakeStore()
    processor = _processor(store)

    async def scenario() -> list[Outcome]:
        return [
            await processor.process(record(telemetry_event(sequence=10), 0)),
            await processor.process(record(telemetry_event(sequence=9), 1)),
            # The first event with a boot epoch beats a hash written without one (epoch 0).
            await processor.process(record(telemetry_event(boot_epoch=OLD_BOOT, sequence=0), 2)),
            # A producer without an epoch, after one with an epoch: epoch 0 is older, refused.
            await processor.process(record(telemetry_event(sequence=11), 3)),
        ]

    assert asyncio.run(scenario()) == [
        Outcome.APPLIED,
        Outcome.STALE,
        Outcome.APPLIED,
        Outcome.STALE,
    ]


# --- budgets: a slow commit, a slow poll ---------------------------------------------------------


def test_a_failed_commit_waits_for_the_usual_cadence_instead_of_every_record() -> None:
    # A commit can take up to the consumer's call deadline (60 s) to fail: one attempt after each
    # record would add up past max.poll.interval.ms.
    now = 0.0
    consumer = FakeConsumer(
        [[record(telemetry_event(sequence=n + 1), n) for n in range(10)]],
    )
    consumer.fail_commits = 100
    store = FakeStore()
    options = WorkerOptions(commit_every_records=5, commit_interval_s=3600.0)
    worker = TelemetryWorker(
        consumer,
        _processor(store),
        history=FakeHistory(),
        dead_letters=FakeDeadLetters(),
        stop=asyncio.Event(),
        options=options,
        monotonic=lambda: now,
    )

    asyncio.run(_run_until_drained(worker, consumer))

    # After the 5th and the 10th record, then the shutdown commit: not once per record.
    assert 100 - consumer.fail_commits == 3


def test_the_worker_beats_after_a_long_poll_too() -> None:
    # A poll can last as long as a commit made in its revoke callback. The batch after it has its
    # own worst case, so the two must not add up in one health-file age.
    now = 0.0
    beats: list[float] = []

    class TimedHealth(FakeHealth):
        async def beat(self) -> None:
            beats.append(now)

    async def slow_poll() -> None:
        nonlocal now
        now += 60.0

    def slow_write(_update: LiveUpdate) -> None:
        nonlocal now
        now += 100.0

    store = FakeStore()
    store.on_apply = slow_write
    consumer = FakeConsumer([[record(telemetry_event(sequence=1), 0)]])
    consumer.before_batch = {0: slow_poll}
    worker = TelemetryWorker(
        consumer,
        _processor(store),
        history=FakeHistory(),
        dead_letters=FakeDeadLetters(),
        stop=asyncio.Event(),
        options=WorkerOptions(),
        health=TimedHealth(),
        monotonic=lambda: now,
    )

    asyncio.run(_run_until_drained(worker, consumer))

    assert beats[:3] == [0.0, 60.0, 160.0]

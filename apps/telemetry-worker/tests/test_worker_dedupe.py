"""Dedupe by event_id (Phase 2 step H3), with fakes.

The pre-check drops records whose `dedupe:v1:{event_id}` mark exists (done by an earlier
delivery) and later copies of an event_id within one batch (the first one wins). The mark is set by
the live write itself (the Lua script, here `FakeStore.apply`), AFTER the history insert. A
duplicate is a terminal outcome handled in offset order, so the commit invariant of H2 still holds:
`_Invariant` checks, at every commit, that each valid record below the committed offset is marked
done and has a document (stored by this run or by an earlier one).
"""

import asyncio
import io
import json
import logging
from collections.abc import Sequence

import pytest
from worker_fakes import (
    TOPIC,
    FakeConsumer,
    FakeDeadLetters,
    FakeHistory,
    FakeStore,
    fixed_now,
    record,
    telemetry_event,
)

from robofleet_telemetry_worker.consume_loop import TelemetryWorker
from robofleet_telemetry_worker.external_systems import (
    ConsumedRecord,
    PartitionKey,
    WorkerFatalError,
)
from robofleet_telemetry_worker.live_state_update import event_digest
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


def _event_id(item: ConsumedRecord) -> str | None:
    try:
        event = json.loads(item.value or b"")
    except ValueError:
        return None
    return event.get("event_id") if isinstance(event, dict) else None


def _mark(item: ConsumedRecord) -> dict[tuple[str, str], str]:
    """The dedupe mark an earlier delivery of `item` would have left (scope -> digest)."""
    update = RecordProcessor(FakeStore(), clock=fixed_now).prepare(item).update
    assert update is not None
    return {(update.robot_id, str(_event_id(item)).lower()): event_digest(update)}


class _Invariant:
    """At each commit: every valid record below the committed offset is marked done (its live
    write ran) and its event has a document."""

    def __init__(
        self, batches: Sequence[Sequence[ConsumedRecord]], store: FakeStore, history: FakeHistory
    ) -> None:
        self.records = [r for batch in batches for r in batch]
        self.store = store
        self.history = history
        self.checked = 0

    def __call__(self, offsets: dict[PartitionKey, int]) -> None:
        documents = {event_id.lower() for event_id in self.history.stored_event_ids()}
        for (topic, partition), next_offset in offsets.items():
            for item in self.records:
                if (item.topic, item.partition) != (topic, partition) or item.offset >= next_offset:
                    continue
                event_id = _event_id(item)
                if event_id is None:
                    continue  # invalid: nothing to wait for
                assert event_id.lower() in self.store.marked_ids(), (
                    f"offset {item.offset} committed unmarked"
                )
                assert event_id.lower() in documents, f"offset {item.offset} has no document"
                self.checked += 1


def _worker(
    batches: list[list[ConsumedRecord]],
    store: FakeStore,
    history: FakeHistory,
    *,
    options: WorkerOptions = FAST,
    stop: asyncio.Event | None = None,
    dead_letters: FakeDeadLetters | None = None,
) -> tuple[TelemetryWorker, FakeConsumer, _Invariant]:
    consumer = FakeConsumer(batches)
    invariant = _Invariant(batches, store, history)
    consumer.on_commit = invariant
    worker = TelemetryWorker(
        consumer,
        RecordProcessor(store, clock=fixed_now),
        history=history,
        dead_letters=dead_letters or FakeDeadLetters(),
        stop=stop or asyncio.Event(),
        options=options,
    )
    return worker, consumer, invariant


async def _run_until_drained(worker: TelemetryWorker, consumer: FakeConsumer) -> None:
    drained = asyncio.Event()
    consumer.on_empty = drained
    task = asyncio.create_task(worker.run())
    waiter = asyncio.create_task(drained.wait())
    done, _ = await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
    if task not in done:
        worker.request_stop()
    waiter.cancel()
    await task


def _telemetry(offset: int, sequence: int, robot: str = "rbt-a") -> ConsumedRecord:
    return record(telemetry_event(robot_id=robot, sequence=sequence), offset)


def test_a_replayed_batch_is_all_duplicates_with_no_new_document_and_no_live_write() -> None:
    batch = [_telemetry(n, n + 1) for n in range(4)]
    store, history = FakeStore(), FakeHistory()
    first, consumer, _ = _worker([batch], store, history)
    asyncio.run(_run_until_drained(first, consumer))
    assert first.counts == {Outcome.APPLIED: 4}
    live_before, calls_before = dict(store.hashes), store.calls

    again, consumer, invariant = _worker([list(batch)], store, history)  # the same records again
    asyncio.run(_run_until_drained(again, consumer))

    assert again.counts == {Outcome.DUPLICATE: 4}
    assert history.batches == [4]  # no second insert
    assert again.history_documents == 0
    assert (store.calls, store.hashes) == (calls_before, live_before)
    assert consumer.commits == [{(TOPIC, 0): 4}]  # duplicates are done: their offsets commit
    assert invariant.checked == 4


def test_within_one_batch_only_the_first_copy_of_an_event_id_is_written() -> None:
    a = telemetry_event(robot_id="rbt-a", sequence=1)
    batch = [record(a, 0), record(a, 1), _telemetry(2, 2), record(a, 3)]
    store, history = FakeStore(), FakeHistory()
    worker, consumer, invariant = _worker([batch], store, history)

    asyncio.run(_run_until_drained(worker, consumer))

    assert worker.counts == {Outcome.APPLIED: 2, Outcome.DUPLICATE: 2}
    assert history.stored_keys() == [("rbt-a", 1), ("rbt-a", 2)]
    assert store.seen == [("rbt-a", 1), ("rbt-a", 2)]
    # One pre-check per batch, each id asked once (the copies are decided in memory).
    assert len(store.dedupe_calls) == 1
    assert len(store.dedupe_calls[0]) == 2
    assert consumer.commits == [{(TOPIC, 0): 4}]
    assert invariant.checked == 4


def test_a_record_the_sequence_guard_calls_stale_is_still_marked_done() -> None:
    store, history = FakeStore(), FakeHistory()
    store.hashes["rbt-a"] = {"last_sequence": "10", "last_boot_epoch": "0"}
    stale = _telemetry(0, 5)
    worker, consumer, _ = _worker([[stale]], store, history)

    asyncio.run(_run_until_drained(worker, consumer))

    assert worker.counts == {Outcome.STALE: 1}
    assert history.stored_event_ids() == [_event_id(stale)]  # its document was written...
    assert _event_id(stale) in store.marked_ids()  # ...so a replay must not write it again


def test_invalid_records_are_neither_checked_nor_marked() -> None:
    store, history = FakeStore(), FakeHistory()
    batch = [record(b"junk", 0), _telemetry(1, 1)]
    worker, consumer, _ = _worker([batch], store, history)

    asyncio.run(_run_until_drained(worker, consumer))

    assert worker.counts == {Outcome.INVALID: 1, Outcome.APPLIED: 1}
    assert store.dedupe_calls == [[("rbt-a", _event_id(batch[1]))]]
    assert store.marked_ids() == {_event_id(batch[1])}


def test_a_batch_without_a_valid_record_makes_no_dedupe_call() -> None:
    store, history = FakeStore(), FakeHistory()
    worker, consumer, _ = _worker([[record(b"junk", 0)]], store, history)

    asyncio.run(_run_until_drained(worker, consumer))

    assert store.dedupe_calls == []
    assert consumer.commits == [{(TOPIC, 0): 1}]


def test_an_unavailable_dedupe_check_is_retried_before_anything_is_written() -> None:
    store, history = FakeStore(), FakeHistory()
    store.fail_dedupe_next = 2
    worker, consumer, invariant = _worker([[_telemetry(0, 1)]], store, history)

    asyncio.run(_run_until_drained(worker, consumer))

    assert len(store.dedupe_calls) == 3
    assert worker.counts == {Outcome.APPLIED: 1}
    assert invariant.checked == 1


def test_a_lasting_dedupe_outage_halts_with_nothing_written_or_committed() -> None:
    store, history = FakeStore(), FakeHistory()
    store.fail_dedupe_next = 99
    worker, consumer, _ = _worker([[_telemetry(0, 1)]], store, history)

    with pytest.raises(WorkerFatalError, match="dedupe"):
        asyncio.run(_run_until_drained(worker, consumer))

    assert len(store.dedupe_calls) == FAST.retry_max_attempts
    assert (history.calls, store.calls, consumer.commits) == (0, 0, [])


def test_a_stop_during_a_dedupe_backoff_leaves_the_batch_unwritten_and_uncommitted() -> None:
    store, history = FakeStore(), FakeHistory()
    store.fail_dedupe_next = 99
    stop = asyncio.Event()
    slow = WorkerOptions(
        commit_every_records=1000,
        commit_interval_s=3600.0,
        retry_initial_delay_s=30.0,
        retry_max_attempts=3,
    )
    worker, consumer, _ = _worker([[_telemetry(0, 1)]], store, history, options=slow, stop=stop)

    async def scenario() -> None:
        task = asyncio.create_task(worker.run())
        for _ in range(1000):
            if store.dedupe_calls or task.done():
                break
            await asyncio.sleep(0.001)
        assert store.dedupe_calls, "the worker never ran the dedupe check"
        stop.set()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(scenario())

    assert (history.calls, store.calls, consumer.commits) == (0, 0, [])


def test_a_duplicate_after_an_undelivered_dead_letter_is_not_committed() -> None:
    store, history, dlq = FakeStore(), FakeHistory(), FakeDeadLetters()
    done_before = _telemetry(1, 7)
    store.marks.update(_mark(done_before))  # done by an earlier delivery
    history.documents.append({"event_id": _event_id(done_before), "meta": {}, "sequence": 7})
    store.reject_sequences = {1}  # offset 0: the live write is refused (WRONGTYPE): DLQ
    dlq.fail_next = 100  # ... and the DLQ is down for good
    worker, consumer, _ = _worker(
        [[_telemetry(0, 1), done_before]], store, history, dead_letters=dlq
    )

    with pytest.raises(WorkerFatalError, match=r"DLQ unavailable.*@0"):
        asyncio.run(_run_until_drained(worker, consumer))

    # Offset 1 is a duplicate, but offset 0 before it is not done (its dead letter is not
    # confirmed): nothing may be committed.
    assert consumer.commits == []


def test_the_stats_line_and_the_stop_log_count_duplicates() -> None:
    stream = io.StringIO()
    configure_logging(stream, level=logging.INFO)
    a = telemetry_event(robot_id="rbt-a", sequence=1)
    store, history = FakeStore(), FakeHistory()
    options = WorkerOptions(commit_every_records=1000, stats_interval_s=0.0)
    worker, consumer, _ = _worker([[record(a, 0), record(a, 1)]], store, history, options=options)

    asyncio.run(_run_until_drained(worker, consumer))

    logs = [json.loads(line) for line in stream.getvalue().splitlines()]
    stats = [entry for entry in logs if entry["msg"] == "worker stats"]
    assert stats
    assert stats[-1]["records_duplicate"] == 1
    assert stats[-1]["records_applied"] == 1
    stopped = next(entry for entry in logs if entry["msg"] == "worker stopped")
    assert (stopped["records_duplicate"], stopped["history_documents"]) == (1, 1)


def test_the_mark_comes_last_so_a_stop_before_the_live_write_gives_a_duplicate_not_a_gap() -> None:
    """Mark-last: a stop after the insert and before the live write leaves the document unmarked.
    Its redelivery is written again (one duplicate document), never dropped (a lost document)."""
    store, history = FakeStore(), FakeHistory()
    store.fail_next = 99  # the live write fails until the stop
    stop = asyncio.Event()
    slow = WorkerOptions(
        commit_every_records=1000,
        commit_interval_s=3600.0,
        retry_initial_delay_s=30.0,
        retry_max_attempts=3,
    )
    item = _telemetry(0, 1)
    worker, consumer, _ = _worker([[item]], store, history, options=slow, stop=stop)

    async def scenario() -> None:
        task = asyncio.create_task(worker.run())
        for _ in range(1000):
            if store.calls or task.done():
                break
            await asyncio.sleep(0.001)
        assert history.calls == 1, "the document was not inserted first"
        stop.set()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(scenario())
    assert history.stored_event_ids() == [_event_id(item)]
    assert store.marks == {}  # not marked: the live write never ran
    assert consumer.commits == []

    store.fail_next = 0
    again, consumer, invariant = _worker([[item]], store, history)
    asyncio.run(_run_until_drained(again, consumer))

    assert again.counts == {Outcome.APPLIED: 1}  # redelivered and written, not a "duplicate"
    assert history.stored_event_ids() == [_event_id(item)] * 2  # one duplicate, never a gap
    assert store.marked_ids() == {_event_id(item)}
    assert invariant.checked == 1


# --- scope and digest (security review S1) -----------------------------------------------------


def test_the_same_event_id_for_another_robot_is_processed_not_a_duplicate() -> None:
    shared = {"event_id": "0193a7c4-0001-7000-8000-0000000000aa"}
    a = record(telemetry_event(robot_id="rbt-a", sequence=1, envelope=shared), 0)
    b = record(telemetry_event(robot_id="rbt-b", sequence=1, envelope=shared), 1)
    store, history = FakeStore(), FakeHistory()
    store.marks.update(_mark(a))  # rbt-a's event was done earlier
    worker, consumer, _ = _worker([[b]], store, history)

    asyncio.run(_run_until_drained(worker, consumer))

    assert worker.counts == {Outcome.APPLIED: 1}  # another robot's mark cannot suppress it
    assert history.stored_keys() == [("rbt-b", 1)]
    assert worker.id_collisions == 0


def test_a_reused_event_id_with_other_content_is_a_counted_collision_and_processed() -> None:
    stream = io.StringIO()
    configure_logging(stream, level=logging.INFO)
    shared = {"event_id": "0193a7c4-0001-7000-8000-0000000000bb"}
    genuine = record(telemetry_event(robot_id="rbt-a", sequence=1, envelope=shared), 0)
    forged = record(telemetry_event(robot_id="rbt-a", sequence=2, envelope=shared), 1)
    store, history = FakeStore(), FakeHistory()
    store.marks.update(_mark(genuine))
    worker, consumer, _ = _worker([[forged]], store, history)

    asyncio.run(_run_until_drained(worker, consumer))

    assert worker.counts == {Outcome.APPLIED: 1}
    assert worker.id_collisions == 1
    assert history.stored_keys() == [("rbt-a", 2)]
    assert store.marks == _mark(genuine)  # first writer wins: the mark is unchanged
    logs = [json.loads(line) for line in stream.getvalue().splitlines()]
    collision = next(e for e in logs if e["msg"].startswith("event_id collision"))
    assert (collision["partition"], collision["offset"]) == (0, 1)
    assert "payload" not in collision
    stopped = next(e for e in logs if e["msg"] == "worker stopped")
    assert stopped["records_id_collision"] == 1


def test_within_a_batch_a_copy_with_other_content_is_a_collision_not_a_duplicate() -> None:
    shared = {"event_id": "0193a7c4-0001-7000-8000-0000000000cc"}
    first = telemetry_event(robot_id="rbt-a", sequence=1, envelope=shared)
    batch = [
        record(first, 0),
        record(telemetry_event(robot_id="rbt-a", sequence=2, envelope=shared), 1),
        record(first, 2),  # byte-identical copy: a duplicate
    ]
    store, history = FakeStore(), FakeHistory()
    worker, consumer, _ = _worker([batch], store, history)

    asyncio.run(_run_until_drained(worker, consumer))

    assert worker.counts == {Outcome.APPLIED: 2, Outcome.DUPLICATE: 1}
    assert worker.id_collisions == 1
    assert history.stored_keys() == [("rbt-a", 1), ("rbt-a", 2)]


def test_upper_and_lower_case_copies_of_an_event_id_share_one_mark() -> None:
    lower = "0193a7c4-0001-7000-8000-0000000000dd"
    item = record(telemetry_event(robot_id="rbt-a", sequence=1, envelope={"event_id": lower}), 0)
    upper = json.loads(item.value or b"")
    upper["event_id"] = lower.upper()
    copy = record(json.dumps(upper).encode(), 1)
    store, history = FakeStore(), FakeHistory()
    worker, consumer, _ = _worker([[item], [copy]], store, history)

    asyncio.run(_run_until_drained(worker, consumer))

    assert worker.counts == {Outcome.APPLIED: 1, Outcome.DUPLICATE: 1}
    assert list(store.marks) == [("rbt-a", lower)]

"""Batched history writes (Phase 2 step H2): the poll batch is the write batch, and the commit
invariant holds on every path.

The invariant: an offset is committed only when EVERY side effect of every record before it is
durable, i.e. each valid record has its document in the history store AND its live-state write
done (applied, or refused by the sequence guard). `_Invariant` checks it at the moment of each
commit, from the fakes' state, for every test below.
"""

import asyncio
import json
from collections.abc import Sequence

import pytest
from worker_fakes import (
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
    ConsumedRecord,
    PartitionKey,
    StoreFatalError,
    WorkerFatalError,
)
from robofleet_telemetry_worker.live_state_update import HistoryDocument, LiveUpdate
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
_HANDLED = {"robot.telemetry.received", "robot.heartbeat.received"}


def _key(value: bytes | None) -> tuple[str, int] | None:
    """(robot_id, sequence) of a valid handled event, None for anything else."""
    try:
        event = json.loads(value or b"")
    except ValueError:
        return None
    if not isinstance(event, dict) or event.get("event_type") not in _HANDLED:
        return None
    return event["payload"]["robot_id"], event["payload"]["sequence"]


class _Invariant:
    """Checks, on each commit, that every valid record below each committed offset has its
    document AND its live-state write, or its dead letter confirmed (H4). Counts the checks so a
    test can prove it ran."""

    def __init__(
        self,
        batches: Sequence[Sequence[ConsumedRecord]],
        store: FakeStore,
        history: FakeHistory,
        dlq: FakeDeadLetters,
    ) -> None:
        self.records = [r for batch in batches for r in batch]
        self.store = store
        self.history = history
        self.dlq = dlq
        self.checked = 0

    def __call__(self, offsets: dict[PartitionKey, int]) -> None:
        documents = set(self.history.stored_keys())
        live = set(self.store.seen)
        dead = set(self.dlq.offsets())
        for (topic, partition), next_offset in offsets.items():
            for item in self.records:
                if (item.topic, item.partition) != (topic, partition) or item.offset >= next_offset:
                    continue
                key = _key(item.value)
                if key is None or item.offset in dead:
                    continue  # ignored, or dead-lettered (delivery confirmed): nothing to wait for
                assert key in documents, f"offset {item.offset} committed without its document"
                assert key in live, f"offset {item.offset} committed without its live write"
                self.checked += 1


def _setup(
    batches: list[list[ConsumedRecord]],
    *,
    options: WorkerOptions = FAST,
    stop: asyncio.Event | None = None,
    assigned: list[PartitionKey] | None = None,
    dead_letters: FakeDeadLetters | None = None,
) -> tuple[TelemetryWorker, FakeConsumer, FakeStore, FakeHistory, _Invariant]:
    store, history = FakeStore(), FakeHistory()
    dlq = dead_letters or FakeDeadLetters()
    consumer = FakeConsumer(batches, assigned=assigned)
    invariant = _Invariant(batches, store, history, dlq)
    consumer.on_commit = invariant
    worker = TelemetryWorker(
        consumer,
        RecordProcessor(store, clock=fixed_now),
        history=history,
        dead_letters=dlq,
        stop=stop or asyncio.Event(),
        options=options,
    )
    return worker, consumer, store, history, invariant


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


def _telemetry(
    offset: int, sequence: int, robot: str = "rbt-a", partition: int = 0
) -> ConsumedRecord:
    return record(telemetry_event(robot_id=robot, sequence=sequence), offset, partition)


# --- one insert per batch, every valid record has a document -----------------------------------


def test_every_valid_record_gets_one_document_in_one_insert_per_batch() -> None:
    batch = [
        _telemetry(0, 1),
        record(heartbeat_event(robot_id="rbt-a", sequence=2), 1),
        record(b"junk", 2),  # invalid: no document, offset still advances
        record(json.dumps({"event_type": "robot.future.event"}).encode(), 3),  # ignored
        _telemetry(4, 3),
    ]
    worker, consumer, store, history, invariant = _setup([batch])

    asyncio.run(_run_until_drained(worker, consumer))

    assert history.batches == [3]  # one insert_many for the whole poll batch
    assert history.stored_keys() == [("rbt-a", 1), ("rbt-a", 2), ("rbt-a", 3)]
    assert heartbeat_doc_has_no_measurements(history.documents[1])
    assert store.seen == [("rbt-a", 1), ("rbt-a", 2), ("rbt-a", 3)]
    assert consumer.commits == [{(TOPIC, 0): 5}]
    assert worker.counts == {Outcome.APPLIED: 3, Outcome.INVALID: 1, Outcome.IGNORED: 1}
    assert worker.history_documents == 3
    assert invariant.checked == 3


def heartbeat_doc_has_no_measurements(document: HistoryDocument) -> bool:
    return document["event_type"] == "robot.heartbeat.received" and "x_m" not in document


def test_the_document_is_durable_before_the_live_state_is_written() -> None:
    worker, consumer, store, history, _ = _setup([[_telemetry(0, 1), _telemetry(1, 2)]])
    order: list[str] = []

    def live_write(update: LiveUpdate) -> None:
        assert (update.robot_id, update.sequence) in history.stored_keys()
        order.append(f"live {update.sequence}")

    store.on_apply = live_write
    history.on_insert = lambda docs: order.append(f"insert {len(docs)}")

    asyncio.run(_run_until_drained(worker, consumer))

    assert order == ["insert 2", "live 1", "live 2"]


def test_a_batch_without_a_valid_record_does_not_call_the_history_store() -> None:
    worker, consumer, _, history, _ = _setup([[record(b"junk", 0), record(None, 1)]])

    asyncio.run(_run_until_drained(worker, consumer))

    assert history.calls == 0
    assert consumer.commits == [{(TOPIC, 0): 2}]


def test_a_stale_replay_still_gets_a_document_until_dedupe_exists() -> None:
    # The sequence guard keeps the LIVE state safe; the history gets a duplicate document, which
    # the dedupe step (H3) removes. Documented, not hidden.
    worker, consumer, store, history, _ = _setup([[_telemetry(0, 5), _telemetry(1, 5)]])

    asyncio.run(_run_until_drained(worker, consumer))

    assert worker.counts == {Outcome.APPLIED: 1, Outcome.STALE: 1}
    assert history.stored_keys() == [("rbt-a", 5), ("rbt-a", 5)]
    assert len(store.applied) == 1


# --- history store errors ----------------------------------------------------------------------


def test_a_history_outage_is_retried_then_the_batch_is_written_and_committed() -> None:
    worker, consumer, _, history, invariant = _setup([[_telemetry(0, 1), _telemetry(1, 2)]])
    history.fail_next = 2  # FAST allows 3 attempts

    asyncio.run(_run_until_drained(worker, consumer))

    assert history.batches == [2, 2, 2]
    assert len(history.documents) == 2
    assert consumer.commits == [{(TOPIC, 0): 2}]
    assert invariant.checked == 2


def test_a_lasting_history_outage_is_fatal_and_commits_nothing_of_that_batch() -> None:
    batches = [[_telemetry(0, 1)], [_telemetry(1, 2), _telemetry(2, 3)]]
    worker, consumer, store, history, invariant = _setup(batches)

    def down_after_first(_docs: Sequence[HistoryDocument]) -> None:
        if history.calls > 1:
            history.fail_next = 1

    history.on_insert = down_after_first

    with pytest.raises(WorkerFatalError, match="history store unavailable after 3 attempts"):
        asyncio.run(worker.run())

    # The first batch is committed by the final commit; nothing of the second one is.
    assert consumer.commits == [{(TOPIC, 0): 1}]
    assert store.seen == [("rbt-a", 1)]  # no live write without its document
    assert history.batches == [1, 2, 2, 2]
    assert invariant.checked == 1


def test_a_partial_failure_retries_only_the_failed_documents() -> None:
    batch = [_telemetry(n, n + 1) for n in range(4)]
    worker, consumer, _, history, invariant = _setup([batch])
    history.flaky = {2: 1, 4: 2}  # sequence 2 fails once, sequence 4 twice (retryable)

    asyncio.run(_run_until_drained(worker, consumer))

    assert history.batches == [4, 2, 1]
    # Exactly one document per record: the documents already stored were not sent again.
    assert sorted(history.stored_keys()) == [("rbt-a", n) for n in range(1, 5)]
    assert consumer.commits == [{(TOPIC, 0): 4}]
    assert invariant.checked == 4


def test_a_partial_failure_past_the_retry_budget_is_fatal() -> None:
    worker, consumer, store, history, _ = _setup([[_telemetry(0, 1), _telemetry(1, 2)]])
    history.flaky = {2: 100}

    with pytest.raises(WorkerFatalError, match="history store unavailable") as caught:
        asyncio.run(worker.run())

    # The exit message names the still-failing codes and records (never the documents), so an
    # unknown code that is in fact permanent points the operator at the record.
    assert str(caught.value) == (
        f"history store unavailable after 3 attempts (1 documents not stored; codes 91;"
        f" first: {TOPIC}[0]@1)"
    )
    assert consumer.commits == []
    assert store.seen == []


def test_a_store_fatal_error_stops_the_worker_without_retrying_or_committing() -> None:
    worker, consumer, store, history, _ = _setup([[_telemetry(0, 1)]])
    history.fatal = StoreFatalError("history store refused the credentials (code 18)")

    with pytest.raises(StoreFatalError):
        asyncio.run(worker.run())

    assert history.calls == 1
    assert consumer.commits == []
    assert store.seen == []


def test_a_rejected_document_is_dead_lettered_and_the_rest_of_the_batch_is_written() -> None:
    batch = [_telemetry(n + 10, n + 1) for n in range(4)]  # offsets 10..13, sequences 1..4
    dlq = FakeDeadLetters()
    worker, consumer, store, history, _invariant = _setup([batch], dead_letters=dlq)
    history.reject_sequences = {3}  # offset 12
    history.flaky = {2: 1}  # a retryable failure before it is still retried first

    asyncio.run(_run_until_drained(worker, consumer))

    assert dlq.offsets() == [12]
    assert dlq.letters[0].error_message == "history document rejected (code 121)"
    assert "rbt-a" not in dlq.letters[0].error_message  # never the payload
    assert store.seen == [("rbt-a", 1), ("rbt-a", 2), ("rbt-a", 4)]  # no live write for it
    assert consumer.commits == [{(TOPIC, 0): 14}]
    assert _invariant.checked == 3


def test_a_rejected_document_whose_dead_letter_fails_commits_only_what_came_before() -> None:
    batch = [_telemetry(n + 10, n + 1) for n in range(4)]  # offsets 10..13, sequences 1..4
    dlq = FakeDeadLetters()
    dlq.fail_next = 100
    first = [_telemetry(9, 0)]
    options = WorkerOptions(
        commit_every_records=1,
        commit_interval_s=3600.0,
        retry_initial_delay_s=0.001,
        retry_max_delay_s=0.002,
        retry_max_attempts=3,
    )
    worker, consumer, store, history, invariant = _setup(
        [first, batch], dead_letters=dlq, options=options
    )
    history.reject_sequences = {3}  # offset 12

    with pytest.raises(WorkerFatalError, match=r"DLQ unavailable.*\[0\]@12"):
        asyncio.run(worker.run())

    # The earlier batch is committed; nothing of the batch holding the undelivered dead letter.
    assert consumer.commits == [{(TOPIC, 0): 10}]
    assert store.seen == [("rbt-a", 0)]
    assert invariant.checked == 1


# --- stop, deadline, rebalance -----------------------------------------------------------------


def test_stop_during_a_history_backoff_abandons_the_batch_uncommitted() -> None:
    options = WorkerOptions(
        commit_every_records=1000,
        commit_interval_s=3600.0,
        retry_initial_delay_s=10.0,
        retry_max_delay_s=10.0,
        retry_max_attempts=5,
        health_interval_s=0.0,
    )
    worker, consumer, store, history, _ = _setup([[_telemetry(0, 1)]], options=options)
    history.fail_next = 100

    async def scenario() -> None:
        task = asyncio.create_task(worker.run())
        await asyncio.wait_for(history.called.wait(), timeout=5)
        worker.request_stop()
        await asyncio.wait_for(task, timeout=5)  # the 10 s backoff is cut short

    asyncio.run(scenario())

    assert consumer.commits == []
    assert store.seen == []


def test_stop_after_the_history_write_finishes_the_batch_and_commits_it() -> None:
    batch = [_telemetry(n, n + 1) for n in range(3)]
    worker, consumer, store, history, invariant = _setup([batch])
    history.on_insert = lambda _docs: worker.request_stop()  # SIGTERM lands mid-batch

    asyncio.run(worker.run())

    assert store.seen == [("rbt-a", 1), ("rbt-a", 2), ("rbt-a", 3)]
    assert consumer.commits == [{(TOPIC, 0): 3}]  # no document left behind without its offset
    assert invariant.checked == 3


def test_stop_before_the_batch_is_written_leaves_it_untouched() -> None:
    stop = asyncio.Event()
    worker, consumer, store, history, _ = _setup([[_telemetry(0, 1)]], stop=stop)

    async def stop_now() -> None:
        stop.set()

    consumer.before_batch[0] = stop_now  # the stop arrives while consume() waits

    asyncio.run(worker.run())

    assert history.calls == 0
    assert store.seen == []
    assert consumer.commits == []


def test_a_deadline_rewind_after_the_history_write_commits_only_what_was_finished() -> None:
    now = [0.0]
    batch = [_telemetry(n, n + 1) for n in range(5)]
    worker, consumer, store, history, invariant = _setup([batch])
    worker._monotonic = lambda: now[0]

    def slow_live(_update: LiveUpdate) -> None:
        now[0] += 100.0

    store.on_apply = slow_live

    asyncio.run(_run_until_drained(worker, consumer))

    assert len(history.documents) == 5  # written once for the batch
    assert store.seen == [("rbt-a", 1), ("rbt-a", 2)]
    assert consumer.rewinds == [{(TOPIC, 0): 2}]
    assert consumer.commits == [{(TOPIC, 0): 2}]
    assert invariant.checked == 2


def test_records_of_a_partition_not_owned_get_no_document() -> None:
    batch = [_telemetry(0, 1, partition=0), _telemetry(5, 1, robot="rbt-b", partition=1)]
    worker, consumer, _, history, _ = _setup([batch], assigned=[(TOPIC, 0)])

    asyncio.run(_run_until_drained(worker, consumer))

    assert history.stored_keys() == [("rbt-a", 1)]
    assert consumer.commits == [{(TOPIC, 0): 1}]


def test_revoke_commits_the_finished_batch_and_lost_drops_it_without_breaking_the_invariant() -> (
    None
):
    batches = [
        [_telemetry(10, 1, partition=0), _telemetry(20, 1, robot="rbt-b", partition=1)],
    ]
    worker, consumer, _, history, invariant = _setup(batches)

    async def revoke_then_lose() -> None:
        assert consumer.revoke_handler is not None
        await consumer.revoke_handler([(TOPIC, 0)], False)
        await consumer.revoke_handler([(TOPIC, 1)], True)

    consumer.before_batch[1] = revoke_then_lose

    asyncio.run(_run_until_drained(worker, consumer))

    assert len(history.documents) == 2
    # Partition 0 committed in its revoke hook; partition 1 lost: its new owner rewrites it
    # (a duplicate document, never a gap).
    assert consumer.commits == [{(TOPIC, 0): 11}]
    assert invariant.checked == 1


def test_finishing_a_batch_after_a_stop_is_bounded_so_shutdown_fits_the_grace_period() -> None:
    # A Redis that answers, but slowly (4 s per write): no error, so no backoff to cut short. The
    # finish budget (10 s) stops the batch, and the rest is redelivered (duplicate documents).
    now = [0.0]
    batch = [_telemetry(n, n + 1) for n in range(10)]
    worker, consumer, store, history, invariant = _setup([batch])
    worker._monotonic = lambda: now[0]  # a fake clock, set before run()
    history.on_insert = lambda _docs: worker.request_stop()

    def slow_live(_update: LiveUpdate) -> None:
        now[0] += 4.0

    store.on_apply = slow_live

    asyncio.run(worker.run())

    assert FAST.stop_finish_budget_s == 10.0
    assert store.seen == [("rbt-a", 1), ("rbt-a", 2), ("rbt-a", 3)]  # at 0, 4 and 8 s
    assert consumer.commits == [{(TOPIC, 0): 3}]
    assert consumer.rewinds == []  # no seek: the consumer closes, the next owner reads them
    assert invariant.checked == 3

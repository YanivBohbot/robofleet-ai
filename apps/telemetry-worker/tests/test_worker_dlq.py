"""Phase 2 step H4: record-caused errors go to the DLQ, environment errors halt (decision D4).

Ports are faked (worker_fakes.py). The commit invariant is checked on every commit: an offset is
pending only when every side effect of its record is durable (document stored and live write
done, or its DLQ delivery confirmed). The real producer is covered by test_worker_dlq_producer.py
and test_telemetry_integration.py.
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
    DeadLetter,
    DeadLetterClass,
    PartitionKey,
    StoreFatalError,
    StoreRejectedError,
    WorkerFatalError,
    WriteResult,
)
from robofleet_telemetry_worker.live_state_update import LiveUpdate
from robofleet_telemetry_worker.logs import configure_logging
from robofleet_telemetry_worker.record_processor import Outcome, RecordProcessor
from robofleet_telemetry_worker.worker_options import WorkerOptions, retry_delay

FAST = WorkerOptions(
    commit_every_records=1000,
    commit_interval_s=3600.0,
    retry_initial_delay_s=0.001,
    retry_max_delay_s=0.002,
    retry_max_attempts=3,
    retry_jitter_ratio=0.0,
    health_interval_s=0.0,
)


_HANDLED = ("robot.telemetry.received", "robot.heartbeat.received")


def _sequence(item: ConsumedRecord) -> int | None:
    try:
        event = json.loads(item.value or b"")
        return int(event["payload"]["sequence"])
    except (ValueError, TypeError, KeyError):
        return None


def _ignored(item: ConsumedRecord) -> bool:
    try:
        return json.loads(item.value or b"").get("event_type") not in _HANDLED
    except (ValueError, AttributeError):
        return False


class _Invariant:
    """On each commit: every record below each committed offset is either dead-lettered (its DLQ
    delivery confirmed) or has both its document and its live write."""

    def __init__(
        self,
        batches: Sequence[Sequence[ConsumedRecord]],
        store: FakeStore,
        history: FakeHistory,
        dlq: FakeDeadLetters,
    ) -> None:
        self.records = [r for batch in batches for r in batch]
        self.store, self.history, self.dlq = store, history, dlq
        self.checked = 0

    def __call__(self, offsets: dict[PartitionKey, int]) -> None:
        documents = {sequence for _robot, sequence in self.history.stored_keys()}
        live = {sequence for _robot, sequence in self.store.seen}
        dead = set(self.dlq.offsets())
        for (topic, partition), next_offset in offsets.items():
            for item in self.records:
                if (item.topic, item.partition) != (topic, partition) or item.offset >= next_offset:
                    continue
                self.checked += 1
                if item.offset in dead or _ignored(item):
                    continue
                sequence = _sequence(item)
                assert sequence is not None, f"offset {item.offset} committed, not dead-lettered"
                assert sequence in documents, f"offset {item.offset} committed without document"
                assert sequence in live, f"offset {item.offset} committed without live write"


def _setup(
    batches: list[list[ConsumedRecord]],
    *,
    store: FakeStore | None = None,
    options: WorkerOptions = FAST,
    stop: asyncio.Event | None = None,
) -> tuple[TelemetryWorker, FakeConsumer, FakeStore, FakeHistory, FakeDeadLetters, _Invariant]:
    store = store or FakeStore()
    history, dlq = FakeHistory(), FakeDeadLetters()
    consumer = FakeConsumer(batches)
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
    return worker, consumer, store, history, dlq, invariant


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


def _logs(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


# --- invalid records ---------------------------------------------------------------------------

# Both are under the 64 KiB cap. Without a verdict they would stop the worker at every restart.
NESTED_TOO_DEEP = b"[" * 30_000 + b"]" * 30_000
HUGE_MAJOR = telemetry_event(envelope={"schema_version": "9" * 5000 + ".0"})


def test_an_invalid_record_goes_to_the_dlq_and_the_next_record_is_applied_and_committed() -> None:
    bad = b'{"not": "an event"'
    batch = [
        record(telemetry_event(sequence=1), 0, key=b"rbt-a"),
        record(bad, 1, key=b"rbt-a", headers=(("trace", b"t-1"),)),
        record(telemetry_event(sequence=2), 2, key=b"rbt-a"),
    ]
    worker, consumer, store, _history, dlq, invariant = _setup([batch])

    asyncio.run(_run_until_drained(worker, consumer))

    assert [letter.record for letter in dlq.letters] == [batch[1]]
    letter = dlq.letters[0]
    assert letter.error_class is DeadLetterClass.INVALID_RECORD
    assert letter.error_message == "not JSON: JSONDecodeError"
    assert letter.record.value == bad  # the original bytes, unchanged
    assert [s for _r, s in store.seen] == [1, 2]
    assert worker.counts == {Outcome.APPLIED: 2, Outcome.INVALID: 1}
    assert worker.dead_letters == 1
    assert consumer.commits == [{(TOPIC, 0): 3}]
    assert invariant.checked == 3


def test_every_kind_of_invalid_record_is_dead_lettered_with_a_reason_and_never_the_payload() -> (
    None
):
    secret = "rbt-payload-marker"
    cases = [
        (b"", "empty record value"),
        (b"[1, 2]", "not a JSON object"),
        (telemetry_event(envelope={"schema_version": "2.0"}), "unsupported schema_version MAJOR"),
        (HUGE_MAJOR, "schema_version missing or not MAJOR.MINOR"),
        (NESTED_TOO_DEEP, "not JSON: RecursionError"),
        (telemetry_event(sequence="7"), "schema validation failed"),
        (telemetry_event(robot_id="rbt-a", envelope={"aggregate_id": "rbt-b"}), "aggregate_id"),
        (telemetry_event(sequence=2**63, robot_id=secret), "64-bit integer"),
        (b"{" + b" " * 70_000 + b"}", "exceeds the 65536-byte limit"),
        # A calendar-invalid date the schema pattern lets through: the reason never quotes the
        # parser's text (security review N5 of H4).
        (telemetry_event(envelope={"occurred_at": "2026-02-30T11:30:00.250Z"}), "valid date"),
    ]
    batch = [record(value, n) for n, (value, _reason) in enumerate(cases)]
    worker, consumer, _store, _history, dlq, _invariant = _setup([batch])

    asyncio.run(_run_until_drained(worker, consumer))

    assert dlq.offsets() == list(range(len(cases)))
    for letter, (_value, reason) in zip(dlq.letters, cases, strict=True):
        assert letter.error_class is DeadLetterClass.INVALID_RECORD
        assert reason in letter.error_message, letter.error_message
        assert secret not in letter.error_message
        assert "99999" not in letter.error_message
        assert "out of range" not in letter.error_message
    assert consumer.commits == [{(TOPIC, 0): len(cases)}]


@pytest.mark.parametrize(
    "poison",
    [
        pytest.param(NESTED_TOO_DEEP, id="nested-too-deep"),
        pytest.param(HUGE_MAJOR, id="5000-digit-major"),
    ],
)
def test_a_poison_record_does_not_stop_the_worker(poison: bytes) -> None:
    first = [record(poison, 0), record(telemetry_event(sequence=1), 1)]
    second = [record(telemetry_event(sequence=2), 2)]  # only read if the worker is still running
    worker, consumer, store, _history, dlq, invariant = _setup([first, second])

    asyncio.run(_run_until_drained(worker, consumer))

    assert [letter.record for letter in dlq.letters] == [first[0]]
    assert dlq.letters[0].error_class is DeadLetterClass.INVALID_RECORD
    assert [s for _r, s in store.seen] == [1, 2]
    assert worker.counts == {Outcome.APPLIED: 2, Outcome.INVALID: 1}
    assert consumer.commits == [{(TOPIC, 0): 3}]
    assert invariant.checked == 3


def test_an_unknown_event_type_is_still_ignored_not_dead_lettered() -> None:
    other = telemetry_event(envelope={"event_type": "robot.future.thing"})
    worker, consumer, _store, _history, dlq, _invariant = _setup([[record(other, 0)]])

    asyncio.run(_run_until_drained(worker, consumer))

    assert dlq.letters == []
    assert dlq.calls == []
    assert worker.counts == {Outcome.IGNORED: 1}
    assert consumer.commits == [{(TOPIC, 0): 1}]


def test_a_duplicate_is_still_skipped_not_dead_lettered() -> None:
    value = telemetry_event(sequence=1)
    worker, consumer, _store, history, dlq, _invariant = _setup(
        [[record(value, 0), record(value, 1)]]
    )

    asyncio.run(_run_until_drained(worker, consumer))

    assert dlq.letters == []
    assert worker.counts == {Outcome.APPLIED: 1, Outcome.DUPLICATE: 1}
    assert len(history.documents) == 1


def test_the_invalid_records_of_a_batch_are_sent_in_one_dlq_call() -> None:
    batch = [record(b"garbage", n) for n in range(1000)]
    batch.append(record(telemetry_event(sequence=1), 1000))
    worker, consumer, store, _history, dlq, _invariant = _setup([batch])

    asyncio.run(_run_until_drained(worker, consumer))

    assert dlq.calls == [1000]
    assert worker.dead_letters == 1000
    assert [s for _r, s in store.seen] == [1]
    assert consumer.commits[-1] == {(TOPIC, 0): 1001}


# --- records the stores reject -----------------------------------------------------------------


def test_a_live_write_the_store_rejects_goes_to_the_dlq_without_a_halt() -> None:
    stream = io.StringIO()
    configure_logging(stream, level=logging.INFO)
    store = FakeStore()
    store.reject_sequences = {2}
    batch = [record(telemetry_event(sequence=n, robot_id="rbt-wt"), n) for n in (1, 2, 3)]
    worker, consumer, store, history, dlq, invariant = _setup([batch], store=store)

    asyncio.run(_run_until_drained(worker, consumer))

    assert dlq.offsets() == [2]
    letter = dlq.letters[0]
    assert letter.error_class is DeadLetterClass.LIVE_WRITE_REJECTED
    # Only the error code of the store's reply, never the reply itself (it names keys).
    assert letter.error_message == "live-state store rejected the write: WRONGTYPE"
    assert [s for _r, s in store.seen] == [1, 3]
    # The script refuses before any write, so the DLQ'd record is NOT marked done: a replay after
    # the key is fixed is processed (H8).
    assert len(store.marks) == 2
    assert len(history.documents) == 3  # its document was stored before the live write failed
    assert worker.counts == {Outcome.APPLIED: 2, Outcome.REJECTED: 1}
    assert consumer.commits == [{(TOPIC, 0): 4}]
    assert invariant.checked == 3
    lines = [line for line in _logs(stream) if line["msg"] == "record sent to the DLQ"]
    assert len(lines) == 1
    assert (lines[0]["offset"], lines[0]["error_class"]) == (2, "live_write_rejected")


def test_a_history_document_the_store_rejects_goes_to_the_dlq_and_skips_its_live_write() -> None:
    batch = [record(telemetry_event(sequence=n, robot_id="rbt-h"), 10 + n) for n in (1, 2, 3)]
    worker, consumer, store, history, dlq, invariant = _setup([batch])
    history.reject_sequences = {2}

    asyncio.run(_run_until_drained(worker, consumer))

    assert dlq.offsets() == [12]
    letter = dlq.letters[0]
    assert letter.error_class is DeadLetterClass.HISTORY_DOCUMENT_REJECTED
    assert letter.error_message == "history document rejected (code 121)"
    # No live write, so no dedupe mark: a replay after the fix stores the document (H8).
    assert [s for _r, s in store.seen] == [1, 3]
    assert len(store.marks) == 2
    assert worker.counts == {Outcome.APPLIED: 2, Outcome.REJECTED: 1}
    assert consumer.commits == [{(TOPIC, 0): 14}]
    assert invariant.checked == 3


def test_an_unexpected_error_from_the_store_halts_and_is_never_dead_lettered() -> None:
    # A bug is not the record's fault: dead-lettering it would empty the stream into the DLQ.
    class BrokenStore(FakeStore):
        async def apply(self, update: LiveUpdate, event_id: str) -> WriteResult:
            raise TypeError("bug")

    worker, consumer, _store, _history, dlq, _invariant = _setup(
        [[record(telemetry_event(sequence=1), 0)]], store=BrokenStore()
    )

    with pytest.raises(WorkerFatalError, match="TypeError"):
        asyncio.run(worker.run())
    assert dlq.letters == []
    assert consumer.commits == []


def test_a_store_that_refuses_every_write_halts_and_is_never_dead_lettered() -> None:
    # e.g. NOPERM or a Lua bug (security review S1 of H4): every record would be refused, so
    # dead-lettering would drain the stream. Halt (exit 1); what came before is committed.
    class RefusingStore(FakeStore):
        async def apply(self, update: LiveUpdate, event_id: str) -> WriteResult:
            if update.sequence == 2:
                raise StoreFatalError("NoPermissionError NOPERM: the worker's Redis user lacks")
            return await super().apply(update, event_id)

    worker, consumer, _store, _history, dlq, invariant = _setup(
        [[record(telemetry_event(sequence=1), 0), record(telemetry_event(sequence=2), 1)]],
        store=RefusingStore(),
    )

    with pytest.raises(StoreFatalError, match="NOPERM"):
        asyncio.run(worker.run())
    assert dlq.letters == []
    assert consumer.commits == [{(TOPIC, 0): 1}]  # offset 1 (the refused record) stays pending
    assert invariant.checked == 1


def test_store_rejected_error_carries_a_safe_reason() -> None:
    error = StoreRejectedError("ResponseError: WRONGTYPE live:v1:robot:rbt-x holds a string")
    assert error.reason == "rejected"
    assert StoreRejectedError("x", reason="WRONGTYPE").reason == "WRONGTYPE"


# --- DLQ produce failures: retried, then a halt without committing the offset ------------------


def test_a_transient_dlq_failure_is_retried_then_delivered() -> None:
    batch = [record(b"garbage", 0), record(telemetry_event(sequence=1), 1)]
    worker, consumer, _store, _history, dlq, _invariant = _setup([batch])
    dlq.fail_next = 2

    asyncio.run(_run_until_drained(worker, consumer))

    assert dlq.calls == [1, 1, 1]
    assert dlq.offsets() == [0]
    assert consumer.commits == [{(TOPIC, 0): 2}]


def test_only_the_undelivered_letters_are_sent_again() -> None:
    batch = [record(b"garbage", n) for n in range(3)]
    worker, consumer, _store, _history, dlq, _invariant = _setup([batch])
    dlq.undelivered = {1: 1}

    asyncio.run(_run_until_drained(worker, consumer))

    assert dlq.calls == [3, 1]
    assert sorted(dlq.offsets()) == [0, 1, 2]
    assert worker.dead_letters == 3
    assert consumer.commits == [{(TOPIC, 0): 3}]


def test_a_lasting_dlq_failure_halts_without_committing_the_poisoned_offset() -> None:
    first = [record(telemetry_event(sequence=1), 0)]
    second = [record(telemetry_event(sequence=2), 1), record(b"garbage", 2)]
    second.append(record(telemetry_event(sequence=3), 3))
    options = WorkerOptions(
        commit_every_records=1,
        commit_interval_s=3600.0,
        retry_initial_delay_s=0.001,
        retry_max_delay_s=0.002,
        retry_max_attempts=3,
        retry_jitter_ratio=0.0,
    )
    worker, consumer, _store, _history, dlq, _invariant = _setup([first, second], options=options)
    dlq.fail_next = 10

    with pytest.raises(WorkerFatalError, match="DLQ unavailable after 3 attempts"):
        asyncio.run(worker.run())

    assert dlq.calls == [1, 1, 1]
    # The first batch is committed; nothing of the batch holding the poisoned record is.
    assert consumer.commits == [{(TOPIC, 0): 1}]


def test_a_lasting_dlq_failure_on_a_rejected_live_write_commits_only_what_came_before() -> None:
    store = FakeStore()
    store.reject_sequences = {2}
    batch = [record(telemetry_event(sequence=n), n) for n in (1, 2, 3)]
    worker, consumer, store, _history, dlq, invariant = _setup([batch], store=store)
    dlq.fail_next = 10

    with pytest.raises(WorkerFatalError, match="DLQ unavailable"):
        asyncio.run(worker.run())

    assert [s for _r, s in store.seen] == [1]
    assert consumer.commits == [{(TOPIC, 0): 2}]  # up to the poisoned offset, never past it
    assert invariant.checked == 1


def test_a_stop_during_a_dlq_backoff_leaves_the_offset_uncommitted() -> None:
    stop = asyncio.Event()
    options = WorkerOptions(
        commit_every_records=1000,
        commit_interval_s=3600.0,
        retry_initial_delay_s=30.0,
        retry_max_delay_s=30.0,
        retry_max_attempts=3,
        retry_jitter_ratio=0.0,
    )
    batch = [record(b"garbage", 0), record(telemetry_event(sequence=1), 1)]
    worker, consumer, store, _history, dlq, _invariant = _setup([batch], stop=stop, options=options)
    dlq.fail_next = 10

    def stop_on_send(_letters: Sequence[DeadLetter]) -> None:
        stop.set()

    dlq.on_send = stop_on_send

    asyncio.run(asyncio.wait_for(worker.run(), timeout=5))

    assert store.seen == []
    assert consumer.commits == []


# --- counters, backoff ------------------------------------------------------------------------


def test_the_stats_line_counts_the_dead_letters() -> None:
    stream = io.StringIO()
    configure_logging(stream, level=logging.INFO)
    worker, consumer, _store, _history, _dlq, _invariant = _setup(
        [[record(b"garbage", 0), record(telemetry_event(sequence=1), 1)]]
    )

    asyncio.run(_run_until_drained(worker, consumer))

    stopped = [line for line in _logs(stream) if line["msg"] == "worker stopped"]
    assert stopped[0]["records_dlq"] == 1
    assert stopped[0]["records_invalid"] == 1
    assert stopped[0]["records_rejected"] == 0


def test_retry_delay_doubles_from_200_ms_caps_at_5_s_and_adds_bounded_jitter() -> None:
    options = WorkerOptions()
    assert [retry_delay(n, options, lambda: 0.0) for n in range(1, 9)] == [
        0.2,
        0.4,
        0.8,
        1.6,
        3.2,
        5.0,
        5.0,
        5.0,
    ]
    # Jitter adds up to half the delay, and the cap still holds.
    assert retry_delay(1, options, lambda: 1.0) == pytest.approx(0.3)
    assert retry_delay(5, options, lambda: 1.0) == pytest.approx(4.8)
    assert retry_delay(6, options, lambda: 1.0) == 5.0
    assert retry_delay(5, options, lambda: 0.25) == pytest.approx(3.6)
    no_jitter = WorkerOptions(retry_jitter_ratio=0.0)
    assert retry_delay(2, no_jitter, lambda: 1.0) == pytest.approx(0.4)


def test_a_rejection_past_the_batch_deadline_rewinds_instead_of_starting_a_dlq_chain() -> None:
    # A live-store chain followed by a DLQ chain must not add up past the deadline (the liveness
    # probe allows 240 s between beats): past it, the rest of the batch is sought back.
    now = [0.0]
    store = FakeStore()
    store.reject_sequences = {2}

    def slow_rejection(update: LiveUpdate) -> None:
        if update.sequence == 2:
            now[0] += 200.0  # the rejected call came after a long live-store chain

    store.on_apply = slow_rejection
    batch = [record(telemetry_event(sequence=n), n) for n in (1, 2, 3)]
    history, dlq = FakeHistory(), FakeDeadLetters()
    consumer = FakeConsumer([batch])
    worker = TelemetryWorker(
        consumer,
        RecordProcessor(store, clock=fixed_now),
        history=history,
        dead_letters=dlq,
        stop=asyncio.Event(),
        options=FAST,
        monotonic=lambda: now[0],
    )

    asyncio.run(_run_until_drained(worker, consumer))

    assert dlq.calls == []
    assert consumer.rewinds == [{(TOPIC, 0): 2}]
    assert consumer.commits == [{(TOPIC, 0): 2}]  # record 1 only
    assert worker.counts == {Outcome.APPLIED: 1}

"""The consume loop: read a batch, write it, and commit only after the writes.

The poll batch is the write batch (H2). Per batch, in this order:
1. prepare every record of an owned partition: decode, validate, build the live update and the
   history document (invalid and ignored records end here; an invalid one keeps its reason);
1b. dedupe (H3): a record whose (robot_id, event_id) is already marked done with the SAME digest
   (`event_digest`: robot_id, boot_epoch, sequence, occurred_at), or that repeats an earlier
   copy of the same batch with the same digest (the first copy wins), becomes DUPLICATE: no
   document, no live write. A different digest is an event_id COLLISION (another producer reused
   the id): counted, logged without payload, and processed normally. A duplicate is still handled
   in offset order below, so its offset becomes pending only after every record before it IN ITS
   PARTITION is done (the commit invariant). Across partitions (the same event sent with another
   key), a copy can be committed as DUPLICATE while the first copy, on another partition, is not
   yet committed: nothing is lost, the first copy's own offset is redelivered if it fails;
2. ONE `insert` of all the documents, retried with the bounded backoff below; a partial failure
   retries only the documents that failed. A document the store rejects for good makes its record
   REJECTED (H4): no live write for it;
2b. ONE DLQ send (H4) of the batch's INVALID and REJECTED records, retried with the same backoff;
   only the letters not confirmed are sent again;
3. the live-state write, record by record, in offset order. A write the store rejects for good
   (WRONGTYPE, a reply outside the protocol) sends that record to the DLQ at once (REJECTED);
4. the offset becomes pending, and is committed on the usual cadence.
Commit invariant: an offset is pending only when every side effect of its record is durable: its
document stored AND its live-state write done, or its DLQ delivery confirmed (acks=all). A record
whose document was stored but whose live write did not happen (stop, deadline rewind, halt, lost
partition) is redelivered and stored again: a duplicate document, never a gap. Dedupe by event_id
(H3) removes most other duplicates. A DLQ'd record whose offset was not committed yet (crash, halt,
stop) is dead-lettered again on redelivery: a duplicate DLQ record, never a lost one.

No dedupe mark for a DLQ'd record (H4). The mark means "document stored and live write done", and a
DLQ'd record has neither: an invalid one has no trustworthy (robot_id, event_id) at all, a REJECTED
one never reaches the Lua script (history rejection) or is refused by it before any write
(WRONGTYPE). So a replay of the DLQ record after the fix (step H8, original bytes, same event_id) is
processed once: it stores the document and marks the event done, and a second replay within the
TTL is a DUPLICATE. Marking it would make the first replay a "duplicate" and lose it for good.
Cost: a record refused by the live write already had its document stored, so its replay adds one
duplicate document (ADR-0006: a duplicate, never a gap).

Why the dedupe mark is set LAST, by the live write, after the insert: a mark set first, followed
by a crash before the insert, would make the redelivered record a "duplicate" and lose its
document for good. Marking last leaves the opposite window, accepted by ADR-0006: a crash, stop,
halt or lost partition between the insert and the live write leaves the document unmarked, so the
redelivery writes it again (one duplicate document, never a gap). Other residual duplicates: a
replay later than TELEMETRY_DEDUPE_TTL_S, and any replay after a Redis restart (no persistence,
ADR-0007).

Error classification (ADR-0006 as amended by decision D4: the DLQ is only for errors CAUSED BY THE
RECORD; an outage is never the record's fault, so it halts after the retry budget, never a DLQ):
- invalid record (larger than TELEMETRY_MAX_RECORD_BYTES, empty, undecodable, nested too deeply,
  not an object, malformed schema_version, unsupported MAJOR, schema-invalid, non-finite number,
  aggregate_id != payload.robot_id, a history document BSON cannot encode or larger than the same
  cap): logged with the error, never the payload, and sent to the DLQ (`invalid_record`). Its
  offset advances once the DLQ confirms it.
- unknown event type: ignored (the topic may carry future event types). Not an error, no DLQ.
- dedupe pre-check (H3): connection errors, timeouts and the server's transient replies (READONLY,
  OOM, BUSY, LOADING, MASTERDOWN, CLUSTERDOWN, TRYAGAIN) are retryable with the same
  bounded backoff, then a halt (exit 1); a stop during its backoff leaves the batch unwritten and
  uncommitted. A refusal of the whole check (e.g. NOPERM) is `StoreFatalError`. A wrong-type
  `dedupe:v1:*` key is not "done": the live write refuses it (WRONGTYPE), a REJECTED record.
  INVALID, IGNORED and REJECTED records are neither checked nor marked.
- history store: connection errors and timeouts are retryable, with the same bounded backoff as
  the live store, then a halt (exit 1, decision D4: an outage is never the record's fault, so it
  never goes to a DLQ). A document the history store rejects for good (codes 2, 121, 10334) makes
  the record REJECTED: DLQ (`history_document_rejected`), no live write.
  A whole-call refusal (authentication, rights) is `StoreFatalError`: exit 1, no retry.
- live store unavailable (connection, timeout, the transient replies above): retryable. The record
  is retried with the bounded backoff and is never skipped. When the budget is spent the worker
  stops with `WorkerFatalError` (exit 1); its offset was never committed, so the restarted worker
  reprocesses it.
- the live store rejects the write for good (`StoreRejectedError`: WRONGTYPE, a reply outside the
  protocol): REJECTED, DLQ (`live_write_rejected`). Note: a wrong-type key sends EVERY later record
  of that robot to the DLQ until the key is fixed; they are replayed with H8.
- the live store refuses every write (`StoreFatalError`: NOPERM, a Lua runtime error, NOSCRIPT,
  an unknown error code; security review S1 of H4): exit 1 after committing what came before,
  never the DLQ, or a broken environment would drain the whole stream into it.
- any other exception while applying a record (a bug): `WorkerFatalError`, exit 1, after
  committing what came before. Not the record's fault, so never dead-lettered: a bug would
  otherwise empty the whole stream into the DLQ.
- DLQ produce fails (no delivery report within the delivery timeout, broker error): retryable, the
  same backoff; then `WorkerFatalError` (exit 1) WITHOUT committing that offset.
Backoff: `retry_delay`, 200 ms x 2^n, plus up to 50 % jitter, capped at 5 s (ADR-0006).

Delivery is at-least-once: a crash between the Redis write and the commit replays records, and the
(boot_epoch, sequence) guard turns the replays into no-ops (outcome `stale`). A producer restart
(a newer boot epoch, ADR-0018) wins at once, and the records of its previous boot are refused.
"""

import asyncio
import random
import time
from collections import Counter
from collections.abc import Callable
from enum import Enum

from robofleet_contracts.common_v1_schema import ConnectivityState

from .external_systems import (
    CommitError,
    ConsumedRecord,
    ConsumerPort,
    DeadLetter,
    DeadLetterClass,
    DeadLetterPort,
    DeadLetterUnavailableError,
    DocumentFailure,
    HealthSignal,
    HistoryStore,
    MarkKey,
    PartitionKey,
    StoreFatalError,
    StoreRejectedError,
    StoreUnavailableError,
    WorkerFatalError,
)
from .live_state_update import event_digest
from .logs import get_logger
from .record_processor import (
    Outcome,
    PreparedRecord,
    RecordProcessor,
    as_duplicate,
    as_rejected,
    mark_key,
    position_of,
    shorten,
)
from .robot_offline_monitor import LivenessMonitor
from .worker_options import WorkerOptions, retry_delay

_log = get_logger("worker")
_MAX_NAMED_RECORDS = 5  # records named in the history-store and DLQ exit messages


class _Rewind(Enum):
    """`_apply_with_retry` result: the batch deadline passed before a DLQ send could start."""

    REWIND = "rewind"


class TelemetryWorker:
    """The consume loop. One task: a batch's documents are inserted first, then its invalid and
    rejected records are dead-lettered, then the live writes run in offset order, one at a time,
    so every offset in `_pending` belongs to a record whose document and live write are both done,
    or whose DLQ delivery is confirmed (the commit invariant)."""

    def __init__(
        self,
        consumer: ConsumerPort,
        processor: RecordProcessor,
        *,
        history: HistoryStore,
        dead_letters: DeadLetterPort,
        stop: asyncio.Event,
        options: WorkerOptions | None = None,
        health: HealthSignal | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        rand: Callable[[], float] = random.random,
        liveness: LivenessMonitor | None = None,
    ) -> None:
        self._consumer = consumer
        self._processor = processor
        self._history = history
        self._dead_letters = dead_letters
        self._liveness = liveness
        # Backoff waits so far (every store, dedupe and DLQ backoff): a batch that waited one is a
        # liveness stall (H5, security review M2).
        self._backoff_waits = 0
        self._rand = rand
        self._stop = stop
        self._options = options or WorkerOptions()
        self._health = health
        self._monotonic = monotonic
        self._pending: dict[PartitionKey, int] = {}
        self._owned: set[PartitionKey] = set()
        self._since_commit = 0
        self._last_commit = monotonic()
        self._last_beat: float | None = None
        self._last_stats = monotonic()
        self.counts: Counter[Outcome] = Counter()
        self.history_documents = 0  # documents the history store confirmed
        self.id_collisions = 0  # records reusing a marked event_id with other content (H3)
        self.dead_letters = 0  # DLQ deliveries confirmed (H4); a re-sent record counts again

    def request_stop(self) -> None:
        self._stop.set()

    @property
    def owned(self) -> frozenset[PartitionKey]:
        """The partitions currently assigned to this member."""
        return frozenset(self._owned)

    async def run(self) -> None:
        """Consume until a stop is requested. Raises WorkerFatalError on a lasting store or DLQ
        outage or a bug (after committing what was written), StoreFatalError when a store refuses
        every write, or the consumer's error."""
        await self._consumer.start(self._on_assign, self._on_revoke)
        _log.info("worker started")
        try:
            while not self._stop.is_set():
                await self._beat()
                records = await self._consumer.poll_batch()
                await self._beat()  # a poll can be long (a commit on revoke): see WorkerOptions
                # H5: the lag is measured right after the poll, before its records are handled,
                # so a boot-epoch reset found in them waits for the NEXT caught-up poll. No lag
                # query once a stop is requested: the shutdown goes straight to the commit.
                monitor = self._liveness
                read_at, backoffs = self._monotonic(), self._backoff_waits
                due = (
                    monitor is not None
                    and not self._stop.is_set()
                    and monitor.due(self._monotonic())
                )
                if monitor is not None and due:
                    caught_up = await self._consumer.caught_up()
                    monitor.note_poll(caught_up=caught_up, now=self._monotonic())
                complete = await self._handle_batch(records)
                if self._commit_due():
                    await self._commit()
                if monitor is not None and not self._stop.is_set():
                    # Security review M2: the lag was measured BEFORE the batch. A batch that
                    # waited a backoff or ran long was not reading the stream, so it is a stall
                    # (gate closed until the next caught-up poll, fallback count restarted) and
                    # gets no round. Otherwise one round, after the batch's side effects, and
                    # after an empty poll too (the fallback); a slow round is a stall as well.
                    if self._stalled(monitor, read_at, backoffs):
                        monitor.note_stall(self._monotonic())
                    elif due and complete:
                        await monitor.tick(self._monotonic())
                        if self._stalled(monitor, read_at, backoffs):
                            monitor.note_stall(self._monotonic())
                self._log_stats()
        finally:
            # Shutdown or crash: commit what was written (never more), then report.
            await self._commit()
            if self._health is not None:
                await self._health.clear()
            _log.info("worker stopped", extra={"fields": self._stats_fields()})

    # --- internals -----------------------------------------------------------------------------

    def _stalled(self, monitor: LivenessMonitor, read_at: float, backoffs: int) -> bool:
        """Whether this iteration stopped reading long enough to matter for liveness (M2): a
        backoff was waited, or `stall_after_s` passed since the end of the poll. Keyed on time
        too, not only on errors: a slow but successful MongoDB flush holds the stream as well."""
        waited = self._backoff_waits != backoffs
        return waited or self._monotonic() - read_at >= monitor.stall_after_s

    async def _handle_batch(self, records: list[ConsumedRecord]) -> bool:
        """Handle one poll batch. True when every record of it was handled (or it was empty);
        False when it ended early (stop, deadline rewind), its rest left uncommitted."""
        if self._stop.is_set():
            return False  # a stop that came during consume(): nothing of this batch is written
        if not records:
            return True
        started = self._monotonic()
        prepared = [self._processor.prepare(record) for record in self._owned_records(records)]
        deduped = await self._drop_duplicates(prepared)
        if deduped is None:
            return False  # stop requested during a dedupe backoff: nothing of the batch is written
        prepared = deduped
        rejected = await self._write_history(prepared)
        if rejected is None:
            return False  # stop requested during a history backoff: the batch is not committed
        for index, failure in rejected.items():
            prepared[index] = as_rejected(
                prepared[index],
                DeadLetterClass.HISTORY_DOCUMENT_REJECTED,
                f"history document rejected (code {failure.code})",
            )
        letters = [item.dead_letter for item in prepared if item.dead_letter is not None]
        if letters and not await self._dead_letter_with_retry(letters):
            return False  # stop requested during a DLQ backoff: the batch is not committed
        # A stop from here on lets the batch finish (no new poll) for at most stop_finish_budget_s:
        # its documents are written, so finishing its live writes avoids duplicate documents on
        # redelivery. A live-store backoff still ends at once on a stop. Whatever is left is not
        # marked pending, so it is redelivered (duplicate documents, never a gap).
        stop_seen: float | None = None
        for index, item in enumerate(prepared):
            now = self._monotonic()
            if now - started >= self._options.batch_deadline_s:
                await self._rewind([p.record for p in prepared[index:]])
                return False
            if self._stop.is_set():
                stop_seen = now if stop_seen is None else stop_seen
                if now - stop_seen >= self._options.stop_finish_budget_s:
                    _log.info(
                        "stop: finish budget spent, the rest of the batch is left uncommitted",
                        extra={"fields": {"records_left": len(prepared) - index}},
                    )
                    return False
            outcome = await self._apply_with_retry(item, started)
            if outcome is None:
                return False  # stop requested during a store or DLQ backoff
            if outcome is _Rewind.REWIND:
                await self._rewind([p.record for p in prepared[index:]])
                return False
            record = item.record
            self.counts[outcome] += 1
            if (
                self._liveness is not None
                and item.update is not None
                and outcome in (Outcome.APPLIED, Outcome.STALE)
            ):
                # The record reached the live write: it feeds the watermark and maps its robot to
                # this partition (H5). A refused older-epoch record is ignored by the tracker.
                self._liveness.observe(record, item.update, self._monotonic())
            self._pending[(record.topic, record.partition)] = record.offset + 1
            self._since_commit += 1
            if self._commit_due():
                await self._commit()
        return True

    def _owned_records(self, records: list[ConsumedRecord]) -> list[ConsumedRecord]:
        owned = []
        for record in records:
            if (record.topic, record.partition) in self._owned:
                owned.append(record)
            else:
                # Fetched before a revoke: no longer ours, its new owner reads it.
                _log.debug(
                    "record of a partition not owned skipped",
                    extra={"fields": {"partition": record.partition, "offset": record.offset}},
                )
        return owned

    async def _drop_duplicates(self, prepared: list[PreparedRecord]) -> list[PreparedRecord] | None:
        """Turn the records already done into DUPLICATE (H3). One pipelined GET per distinct
        (robot_id, event_id) of the batch; a record is a duplicate when its digest equals the
        stored one or, with no stored mark, the one of an earlier copy in this batch (the first
        copy wins). Another digest is an id collision: counted, logged, processed normally. A
        wrong-type mark reads as None: the record goes on, and the live write refuses it
        (WRONGTYPE: a REJECTED record, DLQ). Returns None when a stop came during a backoff."""
        result = list(prepared)
        # The distinct scopes of the batch, in order (dict: insertion-ordered, O(1) membership).
        keys = list(dict.fromkeys(k for k in map(mark_key, prepared) if k is not None))
        if not keys:
            return result
        digests = await self._stored_digests_with_retry(keys)
        if digests is None:
            return None
        reference: dict[MarkKey, str] = {k: d for k, d in zip(keys, digests, strict=True) if d}
        for index, item in enumerate(prepared):
            key = mark_key(item)
            if key is None or item.update is None:
                continue  # invalid or ignored: nothing will be written, nothing to check
            digest = event_digest(item.update)
            known = reference.get(key)
            if known is None:
                reference[key] = digest  # the first copy of the batch sets the reference
            elif known == digest:
                result[index] = as_duplicate(item)
            else:
                self.id_collisions += 1
                _log.warning(
                    "event_id collision: same robot and event_id, other content; processed",
                    extra={"fields": position_of(item.record)},
                )
        duplicates = sum(1 for item in result if item.outcome is Outcome.DUPLICATE)
        if duplicates:
            _log.info(
                "duplicate records skipped",
                extra={"fields": {"records": duplicates, "batch_records": len(result)}},
            )
        return result

    async def _stored_digests_with_retry(self, keys: list[MarkKey]) -> list[str | None] | None:
        attempts = self._options.retry_max_attempts
        for attempt in range(1, attempts + 1):
            try:
                digests = await self._processor.stored_digests(keys)
            except StoreUnavailableError as error:
                if attempt == attempts:
                    raise WorkerFatalError(
                        f"dedupe check unavailable after {attempts} attempts: {shorten(str(error))}"
                    ) from error
                delay = retry_delay(attempt, self._options, self._rand)
                _log.warning(
                    "dedupe check unavailable, retrying",
                    extra={
                        "fields": {
                            "attempt": attempt,
                            "max_attempts": attempts,
                            "retry_in_s": round(delay, 3),
                            "error": shorten(str(error)),
                        }
                    },
                )
                if await self._stopped_within(delay):
                    return None
                continue
            if len(digests) != len(keys):
                raise StoreFatalError("dedupe check returned a wrong number of replies")
            return digests
        raise AssertionError("unreachable")  # pragma: no cover

    async def _write_history(
        self, prepared: list[PreparedRecord]
    ) -> dict[int, DocumentFailure] | None:
        """Insert the batch's documents, retrying only the ones that failed retryably. Returns the
        documents rejected for good, by index in `prepared` ({} when every one is durable), or None
        when a stop came during a backoff. Raises WorkerFatalError when the budget is spent."""
        positions = [i for i, item in enumerate(prepared) if item.document is not None]
        documents = [item.document for item in prepared if item.document is not None]
        rejected: dict[int, DocumentFailure] = {}
        todo = list(range(len(documents)))
        attempts = self._options.retry_max_attempts
        for attempt in range(1, attempts + 1):
            if not todo:
                break
            error_text = ""
            try:
                failures = await self._history.insert([documents[i] for i in todo])
            except StoreUnavailableError as error:
                failures = tuple(DocumentFailure(i, None, retryable=True) for i in range(len(todo)))
                error_text = shorten(str(error))
            retry: list[int] = []
            codes: set[int] = set()
            for failure in failures:
                index = todo[failure.index]
                if failure.retryable:
                    retry.append(index)
                    if failure.code is not None:
                        codes.add(failure.code)
                else:
                    rejected[positions[index]] = failure
            self.history_documents += len(todo) - len(failures)
            todo = retry
            if not todo:
                break
            if attempt == attempts:
                # Where and why, never the documents: an unknown per-document code that is in fact
                # permanent fails here on every restart, and this names the records to look at.
                first = [prepared[positions[i]].record for i in todo[:_MAX_NAMED_RECORDS]]
                where = ", ".join(f"{r.topic}[{r.partition}]@{r.offset}" for r in first)
                raise WorkerFatalError(
                    f"history store unavailable after {attempts} attempts"
                    f" ({len(todo)} documents not stored"
                    f"{'; codes ' + ', '.join(map(str, sorted(codes))) if codes else ''};"
                    f" first: {where})"
                )
            delay = retry_delay(attempt, self._options, self._rand)
            _log.warning(
                "history store unavailable, retrying",
                extra={
                    "fields": {
                        "attempt": attempt,
                        "max_attempts": attempts,
                        "retry_in_s": round(delay, 3),
                        "documents_left": len(todo),
                        "error_codes": sorted(codes),
                        "error": error_text or "some documents failed with a retryable error",
                    }
                },
            )
            if await self._stopped_within(delay):
                return None
        return rejected

    async def _dead_letter_with_retry(self, letters: list[DeadLetter]) -> bool:
        """Send `letters` to the DLQ and wait until each delivery is confirmed, retrying only the
        letters not confirmed. Returns False when a stop came during a backoff (nothing of it is
        pending). Raises WorkerFatalError when the budget is spent: the offsets of these records
        are not pending, so the halt commits nothing at or past them (decision D4)."""
        todo = list(letters)
        attempts = self._options.retry_max_attempts
        for attempt in range(1, attempts + 1):
            error_text = ""
            try:
                failed = await self._dead_letters.send(todo)
            except DeadLetterUnavailableError as error:
                failed = tuple(range(len(todo)))
                error_text = shorten(str(error))
            failed_set = set(failed)
            for index, letter in enumerate(todo):
                if index not in failed_set:
                    self.dead_letters += 1
                    _log.info(
                        "record sent to the DLQ",
                        extra={
                            "fields": {
                                **position_of(letter.record),
                                "error_class": letter.error_class.value,
                            }
                        },
                    )
            todo = [todo[i] for i in sorted(failed_set)]
            if not todo:
                return True
            if attempt == attempts:
                first = [letter.record for letter in todo[:_MAX_NAMED_RECORDS]]
                where = ", ".join(f"{r.topic}[{r.partition}]@{r.offset}" for r in first)
                raise WorkerFatalError(
                    f"DLQ unavailable after {attempts} attempts"
                    f" ({len(todo)} records not dead-lettered; first: {where})"
                )
            delay = retry_delay(attempt, self._options, self._rand)
            _log.warning(
                "DLQ unavailable, retrying",
                extra={
                    "fields": {
                        "attempt": attempt,
                        "max_attempts": attempts,
                        "retry_in_s": round(delay, 3),
                        "records_left": len(todo),
                        "error": error_text or "some deliveries were not confirmed",
                    }
                },
            )
            if await self._stopped_within(delay):
                return False
        raise AssertionError("unreachable")  # pragma: no cover

    async def _rewind(self, rest: list[ConsumedRecord]) -> None:
        """The batch ran past its deadline: seek each partition back to its first unhandled
        record, so the next consume() returns them again (nothing is skipped)."""
        positions: dict[PartitionKey, int] = {}
        for record in rest:
            key = (record.topic, record.partition)
            if key in self._owned and key not in positions:
                positions[key] = record.offset
        _log.warning(
            "batch deadline reached, rewinding the rest of the batch",
            extra={
                "fields": {
                    "deadline_s": self._options.batch_deadline_s,
                    "records_left": len(rest),
                }
            },
        )
        if positions:
            await self._consumer.rewind(positions)

    async def _apply_with_retry(
        self, prepared: PreparedRecord, started: float
    ) -> Outcome | _Rewind | None:
        """The live write of one record, retried while the store is unavailable. A write the store
        rejects for good sends the record to the DLQ (REJECTED), unless the batch deadline (counted
        from `started`) has passed: then REWIND, so a live-store chain followed by a DLQ chain
        never adds up past the deadline (the record is redelivered and refused again). None: a
        stop came during a backoff (the record is not pending)."""
        record = prepared.record
        attempts = self._options.retry_max_attempts
        for attempt in range(1, attempts + 1):
            try:
                return await self._processor.apply(prepared)
            except StoreUnavailableError as error:
                if attempt == attempts:
                    raise WorkerFatalError(
                        f"live-state store unavailable after {attempts} attempts: {error}"
                    ) from error
                delay = retry_delay(attempt, self._options, self._rand)
                _log.warning(
                    "live-state store unavailable, retrying",
                    extra={
                        "fields": {
                            "attempt": attempt,
                            "max_attempts": attempts,
                            "retry_in_s": round(delay, 3),
                            "error": shorten(str(error)),
                            "partition": record.partition,
                            "offset": record.offset,
                        }
                    },
                )
                if await self._stopped_within(delay):
                    return None
            except StoreRejectedError as error:
                # Record-caused (or a key someone else broke): DLQ, then go on (H4). The log has
                # the store's capped text; the DLQ header only its error code.
                _log.error(
                    "live write rejected: record goes to the DLQ",
                    extra={
                        "fields": {
                            **position_of(record),
                            "error_type": type(error).__name__,
                            "error": shorten(str(error)),
                        }
                    },
                )
                if self._monotonic() - started >= self._options.batch_deadline_s:
                    return _Rewind.REWIND
                letter = DeadLetter(
                    record,
                    DeadLetterClass.LIVE_WRITE_REJECTED,
                    f"live-state store rejected the write: {error.reason}",
                )
                if not await self._dead_letter_with_retry([letter]):
                    return None
                return Outcome.REJECTED
            except StoreFatalError as error:
                # The store refuses every write (missing rights, a script bug): not the record's
                # fault, so never dead-lettered, or the whole stream would drain into the DLQ
                # (D4). Halt with exit 1; run() commits what came before. The message carries the
                # error class and code only.
                _log.error(
                    "live-state store refuses every write: halting the worker",
                    extra={"fields": {**position_of(record), "error": shorten(str(error))}},
                )
                raise
            except Exception as error:
                # A bug (an argument check, an unexpected exception): not the record's fault, so
                # never dead-lettered. Halt; run() commits what came before. The class only: the
                # text could quote a server reply or a payload.
                _log.error(
                    "unexpected error while applying a record: halting the worker",
                    extra={"fields": {**position_of(record), "error_type": type(error).__name__}},
                )
                raise WorkerFatalError(
                    f"{record.topic}[{record.partition}]@{record.offset}: unexpected"
                    f" {type(error).__name__} while applying the record"
                ) from error
        raise AssertionError("unreachable")  # pragma: no cover

    async def _stopped_within(self, delay_s: float) -> bool:
        """Wait out one backoff delay; True when a stop came during it."""
        self._backoff_waits += 1
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=delay_s)
        except TimeoutError:
            return False
        return True

    def _commit_due(self) -> bool:
        if not self._pending:
            return False
        if self._since_commit >= self._options.commit_every_records:
            return True
        return self._monotonic() - self._last_commit >= self._options.commit_interval_s

    async def _commit(self, partitions: list[PartitionKey] | None = None) -> None:
        for key in [key for key in self._pending if key not in self._owned]:
            del self._pending[key]  # ownership gone: a commit would fail; its new owner reads it
        keys = list(self._pending) if partitions is None else partitions
        offsets = {key: self._pending[key] for key in keys if key in self._pending}
        if not offsets:  # never commit an empty list (librdkafka raises _NO_OFFSET)
            return
        try:
            await self._consumer.commit(offsets)
        except CommitError as error:
            # Kept pending: the next commit carries them again. If the partition moves meanwhile,
            # the new owner reprocesses from the last committed offset (the sequence guard holds).
            _log.warning("offset commit failed", extra={"fields": {"error": shorten(str(error))}})
        else:
            for key, offset in offsets.items():
                if self._pending.get(key) == offset:
                    del self._pending[key]
        if partitions is None:
            # After a failure too: a commit can take a minute to fail, so the next one waits for the
            # usual cadence instead of following every record (the budget of WorkerOptions).
            self._since_commit = 0
            self._last_commit = self._monotonic()

    async def _on_assign(self, partitions: list[PartitionKey]) -> None:
        self._owned.update(partitions)
        if self._liveness is not None:
            self._liveness.assign(partitions)  # re-arms the lag gate (D6)

    async def _on_revoke(self, partitions: list[PartitionKey], lost: bool) -> None:
        """Rebalance hook. It runs while the loop waits in poll_batch, so no record is in flight.
        Revoked: commit their written offsets now, while this member still owns them. Lost:
        ownership is already gone, so a commit would fail; drop them (they are redelivered)."""
        if lost:
            self._owned.difference_update(partitions)
        else:
            await self._commit(partitions)
            self._owned.difference_update(partitions)
        for key in partitions:
            self._pending.pop(key, None)
        if self._liveness is not None:
            self._liveness.revoke(partitions)  # their robots are no longer judged here (D6)
        _log.info(
            "partitions lost" if lost else "partitions revoked",
            extra={"fields": {"partitions": [f"{t}[{p}]" for t, p in partitions]}},
        )

    def _stats_fields(self) -> dict[str, int]:
        fields = {
            **{f"records_{o.value}": self.counts[o] for o in Outcome},
            "history_documents": self.history_documents,
            "records_id_collision": self.id_collisions,
            "records_dlq": self.dead_letters,
        }
        if self._liveness is not None:
            # H5: connectivity moves confirmed by Redis since the start (not the current counts).
            transitions = self._liveness.transitions
            fields["liveness_checks"] = self._liveness.checks
            fields["transitions_to_stale"] = transitions[ConnectivityState.STALE]
            fields["transitions_to_offline"] = transitions[ConnectivityState.OFFLINE]
        return fields

    def _log_stats(self) -> None:
        now = self._monotonic()
        if now - self._last_stats >= self._options.stats_interval_s:
            self._last_stats = now
            _log.info("worker stats", extra={"fields": self._stats_fields()})

    async def _beat(self) -> None:
        if self._health is None:
            return
        now = self._monotonic()
        if self._last_beat is None or now - self._last_beat >= self._options.health_interval_s:
            await self._health.beat()
            self._last_beat = now

"""Application: prepare and apply records, and the consume loop that commits only after the writes.

Ports (implemented by the adapters, faked in the unit tests):
- `LiveStateStore.apply(update, event_id)`: atomic sequence-guarded write of the live:v1 hash
  that also marks the event done (`dedupe:v1:{robot_id}:{event_id}` = the event's digest, Phase 2
  step H3), in the same atomic step, whatever the guard's verdict. Raises `StoreUnavailableError`
  (retryable) or `StoreRejectedError` (deterministic, not retryable).
- `LiveStateStore.stored_digests(marks)` (H3): one pipelined round trip; for each
  (robot_id, event_id), the digest stored by an earlier delivery, or None.
- `HistoryStore.insert(documents)` (Phase 2 step H2): one unordered bulk insert into
  `telemetry.samples`. Returns the documents it did NOT store, each retryable or not; raises
  `StoreUnavailableError` when the whole call failed transiently (nothing is known), or
  `StoreFatalError` when the store refuses every write (credentials, rights): not retryable.
- `ConsumerPort`: batches of records, explicit offset commits, rewind, rebalance hooks.

The poll batch is the write batch (H2). Per batch, in this order:
1. prepare every record of an owned partition: decode, validate, build the live update and the
   history document (invalid and ignored records end here);
1b. dedupe (H3): a record whose (robot_id, event_id) is already marked done with the SAME digest
   (`domain.event_digest`: robot_id, boot_epoch, sequence, occurred_at), or that repeats an earlier
   copy of the same batch with the same digest (the first copy wins), becomes DUPLICATE: no
   document, no live write. A different digest is an event_id COLLISION (another producer reused
   the id): counted, logged without payload, and processed normally. A duplicate is still handled
   in offset order below, so its offset becomes pending only after every record before it IN ITS
   PARTITION is done (the commit invariant). Across partitions (the same event sent with another
   key), a copy can be committed as DUPLICATE while the first copy, on another partition, is not
   yet committed: nothing is lost, the first copy's own offset is redelivered if it fails;
2. ONE `insert` of all the documents, retried with the bounded backoff below; a partial failure
   retries only the documents that failed;
3. the live-state write, record by record, in offset order;
4. the offset becomes pending, and is committed on the usual cadence.
Commit invariant: an offset is pending only when every side effect of its record is durable (its
document stored AND its live-state write done). A record whose document was stored but whose live
write did not happen (stop, deadline rewind, halt, lost partition) is redelivered and stored again:
a duplicate document, never a gap. Dedupe by event_id (H3) removes most other duplicates.

Why the dedupe mark is set LAST, by the live write, after the insert: a mark set first, followed
by a crash before the insert, would make the redelivered record a "duplicate" and lose its
document for good. Marking last leaves the opposite window, accepted by ADR-0006: a crash, stop,
halt or lost partition between the insert and the live write leaves the document unmarked, so the
redelivery writes it again (one duplicate document, never a gap). Other residual duplicates: a
replay later than TELEMETRY_DEDUPE_TTL_S, and any replay after a Redis restart (no persistence,
ADR-0007).

Error classification (ADR-0006):
- invalid record (larger than TELEMETRY_MAX_RECORD_BYTES, undecodable, unsupported MAJOR,
  schema-invalid, non-finite number, a history document BSON cannot encode or larger than the same
  cap): logged with the error, never the payload, and SKIPPED. Its offset advances like any other
  terminal outcome.
  Phase 1 limitation: there is no DLQ yet (Phase 2), so the record is only in the logs.
- unknown event type: ignored (the topic may carry future event types).
- dedupe pre-check (H3): connection errors, timeouts, READONLY and OOM are retryable with the same
  bounded backoff, then a halt (exit 1); a stop during its backoff leaves the batch unwritten and
  uncommitted. A refusal of the whole check (e.g. NOPERM) is `StoreFatalError`. A wrong-type
  `dedupe:v1:*` key is not "done": the live write refuses it (WRONGTYPE), a POISON record.
  INVALID and IGNORED records are neither checked nor marked (nothing is written for them).
- history store: connection errors and timeouts are retryable, with the same bounded backoff as
  the live store, then a halt (exit 1, decision D4: an outage is never the record's fault, so it
  never goes to a DLQ). A document the history store rejects for good (e.g. a validation error) is
  a POISON record (below): Phase 2 step H4 routes it to the DLQ; until then the worker halts on it.
  A whole-call refusal (authentication, rights) is `StoreFatalError`: exit 1, no retry.
- store unavailable: retryable. The record is retried with a bounded exponential backoff and is
  never skipped. When the budget is spent the worker stops with `WorkerFatalError` and exits
  non-zero; its offset was never committed, so the restarted worker reprocesses it.
- anything else while processing a record (the store rejects the write, a bug in the mapping): a
  POISON record. Retrying cannot help and skipping would hide a bug, so the worker logs it (no
  payload), commits what was written before it, and stops with `PoisonRecordError`. Phase 2 routes
  such records to the DLQ instead.

Delivery is at-least-once: a crash between the Redis write and the commit replays records, and the
(boot_epoch, sequence) guard turns the replays into no-ops (outcome `stale`). A producer restart
(a newer boot epoch, ADR-0018) wins at once, and the records of its previous boot are refused.
"""

import asyncio
import json
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol

from bson import encode as bson_encode
from bson.errors import BSONError
from pydantic import ValidationError

from robofleet_contracts.events.robot_heartbeat_received_v1_schema import RobotHeartbeatReceived
from robofleet_contracts.events.robot_telemetry_received_v1_schema import RobotTelemetryReceived

from .domain import (
    HistoryDocument,
    LiveUpdate,
    NonFiniteNumberError,
    event_digest,
    from_heartbeat,
    from_telemetry,
    history_document,
)
from .logs import correlation_id_var, get_logger

SUPPORTED_MAJOR = 1
# Default of TELEMETRY_MAX_RECORD_BYTES: a record value (and its encoded history document) above
# this size is invalid. A simulator telemetry event is about 1-2 KiB.
DEFAULT_MAX_RECORD_BYTES = 64 * 1024
_VERSION = re.compile(r"^([0-9]+)[.]([0-9]+)$")
_MAX_ERROR_CHARS = 1000
_MAX_NAMED_RECORDS = 5  # records named in the history-store exit message

PartitionKey = tuple[str, int]
MarkKey = tuple[str, str]
"""(robot_id, lower-case event_id): what a dedupe mark is scoped to (H3)."""
"""(topic, partition)."""
AssignHandler = Callable[[list[PartitionKey]], Awaitable[None]]
"""Called with the partitions this member now owns."""
RevokeHandler = Callable[[list[PartitionKey], bool], Awaitable[None]]
"""Called with the partitions going away and `lost` (True: ownership already gone)."""
Clock = Callable[[], datetime]

_log = get_logger("worker")


class Outcome(StrEnum):
    APPLIED = "applied"
    STALE = "stale"  # guard: (boot_epoch, sequence) not newer than the stored pair
    INVALID = "invalid"
    IGNORED = "ignored"
    # H3: event_id already marked done, or repeated within the batch: nothing written
    DUPLICATE = "duplicate"


class WriteResult(StrEnum):
    APPLIED = "applied"
    # Applied with a newer producer boot epoch than the stored one: the producer restarted, and its
    # sequence started again (ADR-0018).
    APPLIED_NEW_EPOCH = "applied_new_epoch"
    STALE = "stale"
    # Same boot epoch and a stale sequence, yet the event time is newer than the stored
    # last_seen_at: the producer probably reset its counter WITHOUT a new boot epoch (a producer
    # older than schema 1.1, which sends no boot epoch).
    STALE_NEWER_EVENT_TIME = "stale_newer_event_time"
    # Refused: an older boot epoch than the stored one (a record from before a producer restart).
    STALE_OLD_EPOCH = "stale_old_epoch"


_APPLIED = frozenset({WriteResult.APPLIED, WriteResult.APPLIED_NEW_EPOCH})
_INFO_LOGS = {
    WriteResult.APPLIED_NEW_EPOCH: "newer producer boot epoch: producer restart, sequence restarts",
    WriteResult.STALE_OLD_EPOCH: "event refused: older producer boot epoch than the stored one",
    WriteResult.STALE_NEWER_EVENT_TIME: (
        "stale sequence with a newer event time in the same boot epoch: producer counter reset?"
    ),
}


class StoreUnavailableError(Exception):
    """The live-state store cannot be written right now (retryable)."""


class StoreRejectedError(Exception):
    """The store refused the write for a reason a retry cannot fix (e.g. WRONGTYPE)."""


class StoreFatalError(Exception):
    """A store refuses every write for a reason no retry fixes (authentication, missing rights,
    configuration). Not the record's fault, so never a poison record: the worker exits 1."""


class CommitError(Exception):
    """An offset commit failed. Not fatal: the records are redelivered and dedupe by sequence."""


class WorkerFatalError(Exception):
    """The worker cannot go on (retry budget spent); the process exits non-zero and restarts."""


class PoisonRecordError(WorkerFatalError):
    """A record failed with a non-retryable error. The worker halts on it (no DLQ in Phase 1)."""


@dataclass(frozen=True)
class ConsumedRecord:
    topic: str
    partition: int
    offset: int
    value: bytes | None


@dataclass(frozen=True)
class DocumentFailure:
    """A document the history store did not store. `index` is its position in the list given to
    `insert`; `code` is the store's error code (logged, never the document)."""

    index: int
    code: int | None
    retryable: bool


class HistoryStore(Protocol):
    async def insert(self, documents: Sequence[HistoryDocument]) -> tuple[DocumentFailure, ...]:
        """Unordered bulk insert. Returns the documents NOT stored (empty: all are durable)."""
        ...

    async def close(self) -> None: ...


class LiveStateStore(Protocol):
    async def stored_digests(self, marks: Sequence["MarkKey"]) -> list[str | None]:
        """The digest stored for each (robot_id, event_id), or None (no mark, or a mark of the
        wrong type, which the live write then refuses). Raises StoreUnavailableError (retryable)
        or StoreFatalError (the store refuses the check itself)."""
        ...

    async def apply(self, update: LiveUpdate, event_id: str) -> WriteResult:
        """APPLIED if written; a STALE* result if the sequence guard refused it. Either way the
        event is marked done, in the same atomic step."""
        ...

    async def close(self) -> None: ...


class ConsumerPort(Protocol):
    async def start(self, on_assign: AssignHandler, on_revoke: RevokeHandler) -> None: ...

    async def poll_batch(self) -> list[ConsumedRecord]: ...

    async def commit(self, offsets: dict[PartitionKey, int]) -> None:
        """Commit `offsets` (the NEXT offset to read, per partition). Raises CommitError."""
        ...

    async def rewind(self, positions: dict[PartitionKey, int]) -> None:
        """Make the next poll_batch start again at these offsets (records fetched, not handled)."""
        ...

    async def close(self) -> None: ...


class HealthSignal(Protocol):
    async def beat(self) -> None: ...

    async def clear(self) -> None: ...


class _Invalid(Exception):
    """Internal: the record is invalid; the message is safe to log (no payload)."""


def _cap(text: str) -> str:
    return text if len(text) <= _MAX_ERROR_CHARS else text[: _MAX_ERROR_CHARS - 3] + "..."


def _validation_summary(error: ValidationError) -> str:
    # include_input=False: the default message echoes `input_value`, i.e. the untrusted payload.
    details = error.errors(include_input=False, include_url=False, include_context=False)
    parts = [f"{'.'.join(str(loc) for loc in item['loc'])}: {item['msg']}" for item in details]
    return _cap("; ".join(parts))


_Model = type[RobotTelemetryReceived] | type[RobotHeartbeatReceived]
_HANDLED: dict[str, _Model] = {
    "robot.telemetry.received": RobotTelemetryReceived,
    "robot.heartbeat.received": RobotHeartbeatReceived,
}


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class PreparedRecord:
    """A record after decoding and validation. `outcome` is set for a terminal record (invalid or
    ignored: nothing to write); otherwise `update` and `document` are its two side effects."""

    record: ConsumedRecord
    outcome: Outcome | None = None
    update: LiveUpdate | None = None
    document: HistoryDocument | None = None
    correlation_id: str | None = None
    event_type: str = ""
    event_id: str | None = None


def _mark_key(item: PreparedRecord) -> MarkKey | None:
    """The dedupe scope of a record that will be written; None for an invalid or ignored one."""
    if item.event_id is None or item.document is None or item.update is None:
        return None
    return (item.update.robot_id, item.event_id.lower())


def _duplicate(item: PreparedRecord) -> PreparedRecord:
    """A record already done: terminal, nothing to write (no document, no live update)."""
    return replace(item, outcome=Outcome.DUPLICATE, update=None, document=None)


def _where(record: ConsumedRecord) -> dict[str, Any]:
    return {"topic": record.topic, "partition": record.partition, "offset": record.offset}


class RecordProcessor:
    """`prepare`: decode -> envelope check -> Pydantic validation -> domain mapping (live update and
    history document). `apply`: the live-state write. The worker writes the history documents of a
    whole batch between the two."""

    def __init__(
        self,
        store: LiveStateStore,
        clock: Clock = _utc_now,
        *,
        max_record_bytes: int = DEFAULT_MAX_RECORD_BYTES,
    ) -> None:
        self._store = store
        self._clock = clock
        self._max_record_bytes = max_record_bytes

    async def process(self, record: ConsumedRecord) -> Outcome:
        """The live-state path of one record (prepare, then apply), without the history write or
        the dedupe pre-check (tests of the mapping and of the guard)."""
        return await self.apply(self.prepare(record))

    async def stored_digests(self, marks: Sequence["MarkKey"]) -> list[str | None]:
        return await self._store.stored_digests(marks)

    def prepare(self, record: ConsumedRecord) -> PreparedRecord:
        """Pure CPU work, no I/O. Logs and returns a terminal record when it is invalid or of an
        event type this worker does not handle."""
        where = _where(record)
        try:
            event = self._decode(record.value, self._max_record_bytes)
        except _Invalid as error:
            _log.warning(
                "invalid record skipped", extra={"fields": {**where, "error": _cap(str(error))}}
            )
            return PreparedRecord(record, outcome=Outcome.INVALID)
        if event is None:
            _log.debug("record ignored: event type not handled", extra={"fields": where})
            return PreparedRecord(record, outcome=Outcome.IGNORED)

        correlation_id = event.correlation_id.root
        token = correlation_id_var.set(correlation_id)
        try:
            now = self._clock()
            update = (
                from_telemetry(event, now)
                if isinstance(event, RobotTelemetryReceived)
                else from_heartbeat(event, now)
            )
            # ingested_at = the worker's clock (the time-series time field, decision D3).
            document = history_document(event, now)
            # Encode once here, so a document BSON cannot encode (an integer beyond int64, a string
            # that is not valid UTF-8) or a too large one is THIS record's fault, caught before the
            # batch insert: there it would fail the whole call. PyMongo encodes it again on insert.
            document_bytes = len(bson_encode(document))
        except (ValueError, OverflowError, BSONError) as error:
            # ValueError: non-finite number, calendar-invalid date, int64 overflow, and
            # UnicodeEncodeError (a subclass). OverflowError, BSONError: BSON encoding. The error
            # class only for the encoding errors: their text can quote the value.
            reason = (
                _cap(str(error))
                if type(error) in (ValueError, NonFiniteNumberError)
                else f"history document not encodable: {type(error).__name__}"
            )
            _log.warning("invalid record skipped", extra={"fields": {**where, "error": reason}})
            return PreparedRecord(record, outcome=Outcome.INVALID)
        finally:
            correlation_id_var.reset(token)
        if document_bytes > self._max_record_bytes:
            _log.warning(
                "invalid record skipped",
                extra={
                    "fields": {
                        **where,
                        "error": "history document too large",
                        "size_bytes": document_bytes,
                        "max_bytes": self._max_record_bytes,
                    }
                },
            )
            return PreparedRecord(record, outcome=Outcome.INVALID)
        return PreparedRecord(
            record,
            update=update,
            document=document,
            correlation_id=correlation_id,
            event_type=event.event_type,
            event_id=event.event_id.root,
        )

    async def apply(self, prepared: PreparedRecord) -> Outcome:
        """The live-state write of a prepared record (a terminal record returns its outcome).
        StoreUnavailableError (retryable) and StoreRejectedError (poison) propagate."""
        if prepared.outcome is not None or prepared.update is None or prepared.event_id is None:
            return prepared.outcome or Outcome.IGNORED
        update = prepared.update
        where = _where(prepared.record)
        token = correlation_id_var.set(prepared.correlation_id)
        try:
            result = await self._store.apply(update, prepared.event_id)
            outcome = Outcome.APPLIED if result in _APPLIED else Outcome.STALE
            message = _INFO_LOGS.get(result)
            if message is not None:
                _log.info(
                    message,
                    extra={
                        "fields": {
                            **where,
                            "robot_id": update.robot_id,
                            "boot_epoch": update.boot_epoch,
                            "sequence": update.sequence,
                        }
                    },
                )
            _log.debug(
                "record processed",
                extra={
                    "fields": {
                        **where,
                        "outcome": outcome.value,
                        "event_type": prepared.event_type,
                        "robot_id": update.robot_id,
                        "boot_epoch": update.boot_epoch,
                        "sequence": update.sequence,
                    }
                },
            )
            return outcome
        finally:
            correlation_id_var.reset(token)

    @staticmethod
    def _decode(
        value: bytes | None, max_bytes: int
    ) -> RobotTelemetryReceived | RobotHeartbeatReceived | None:
        """The validated event, None for an event type this worker does not handle, or _Invalid."""
        if not value:
            raise _Invalid("empty record value")
        if len(value) > max_bytes:
            # Before any parsing: a huge value must not be turned into Python objects. The size
            # only, never the content.
            raise _Invalid(f"record value of {len(value)} bytes exceeds the {max_bytes}-byte limit")
        try:
            data: Any = json.loads(value)
        except ValueError as error:  # includes UnicodeDecodeError
            raise _Invalid(f"not JSON: {type(error).__name__}") from None
        if not isinstance(data, dict):
            raise _Invalid("not a JSON object")
        event_type = data.get("event_type")
        if not isinstance(event_type, str):
            raise _Invalid("event_type missing or not a string")
        model = _HANDLED.get(event_type)
        if model is None:
            return None
        version = data.get("schema_version")
        match = _VERSION.fullmatch(version) if isinstance(version, str) else None
        if match is None:
            raise _Invalid("schema_version missing or not MAJOR.MINOR")
        if int(match.group(1)) != SUPPORTED_MAJOR:
            raise _Invalid(f"unsupported schema_version MAJOR {match.group(1)} (supported: 1)")
        try:
            # From the bytes, like the contract tests: the JSON-mode rules are the contract's.
            event = model.model_validate_json(value)
        except ValidationError as error:
            raise _Invalid(f"schema validation failed: {_validation_summary(error)}") from None
        if event.aggregate_id != event.payload.robot_id.root:
            raise _Invalid("aggregate_id does not match payload.robot_id")
        return event


@dataclass(frozen=True)
class WorkerOptions:
    # Commit after this many processed records or this much time, whichever comes first, plus on
    # shutdown and on partition revoke.
    commit_every_records: int = 100
    commit_interval_s: float = 1.0
    # Store outage: exponential backoff, bounded, the same for the history insert of a batch and
    # for the live write of one record. The default budget is 7 waits
    # (0.2 + 0.4 + 0.8 + 1.6 + 3.2 + 5 + 5 = 16.2 s) plus up to 8 timeouts of 5 s (Redis socket
    # timeout; MongoDB server selection, connect and socket timeouts), so about 56 s at worst. A
    # batch can hold many slow records, so it is bounded by `batch_deadline_s` instead (below).
    retry_initial_delay_s: float = 0.2
    retry_max_delay_s: float = 5.0
    retry_max_attempts: int = 8
    # Per-batch deadline, counted from the start of the batch (so the history insert is inside it)
    # and checked between live writes: past it, the rest of the batch is rewound and the loop goes
    # back to consume(). Worst case between two consume() calls: deadline + one retry chain
    # (150 + 56 s = 206 s; the dedupe check's and the insert's own chains, at most 56 s each, so
    # 112 s together, end before the deadline), under
    # the consumer's max.poll.interval.ms (300 s, default = half of it), so the group never evicts
    # a worker that is slowly working through a store outage.
    batch_deadline_s: float = 150.0
    # After a stop request, how long the batch in hand may go on with its live writes (its
    # documents are already written, so finishing avoids duplicates on redelivery). Bounded, so a
    # slow but answering Redis cannot push the shutdown past Kubernetes' 30 s grace period: this
    # budget + one call in flight (5 s timeout) + the final commit and the closes.
    stop_finish_budget_s: float = 10.0
    # Minimum time between two touches of the health file.
    health_interval_s: float = 5.0
    # Minimum time between two "worker stats" log lines (the counters of the stop log).
    stats_interval_s: float = 60.0


class TelemetryWorker:
    """The consume loop. One task: a batch's documents are inserted first, then the live writes run
    in offset order, one at a time, so every offset in `_pending` belongs to a record whose
    document and live write are both done (the commit invariant)."""

    def __init__(
        self,
        consumer: ConsumerPort,
        processor: RecordProcessor,
        *,
        history: HistoryStore,
        stop: asyncio.Event,
        options: WorkerOptions | None = None,
        health: HealthSignal | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._consumer = consumer
        self._processor = processor
        self._history = history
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

    def request_stop(self) -> None:
        self._stop.set()

    @property
    def owned(self) -> frozenset[PartitionKey]:
        """The partitions currently assigned to this member."""
        return frozenset(self._owned)

    async def run(self) -> None:
        """Consume until a stop is requested. Raises WorkerFatalError on a lasting store outage,
        PoisonRecordError on a non-retryable record error (both after committing what was
        written), StoreFatalError when a store refuses every write, or the consumer's error."""
        await self._consumer.start(self._on_assign, self._on_revoke)
        _log.info("worker started")
        try:
            while not self._stop.is_set():
                await self._beat()
                await self._handle_batch(await self._consumer.poll_batch())
                if self._commit_due():
                    await self._commit()
                self._log_stats()
        finally:
            # Shutdown or crash: commit what was written (never more), then report.
            await self._commit()
            if self._health is not None:
                await self._health.clear()
            _log.info("worker stopped", extra={"fields": self._stats_fields()})

    # --- internals -----------------------------------------------------------------------------

    async def _handle_batch(self, records: list[ConsumedRecord]) -> None:
        if not records or self._stop.is_set():
            return  # a stop that came during consume(): nothing of this batch is written
        started = self._monotonic()
        prepared = [self._processor.prepare(record) for record in self._owned_records(records)]
        deduped = await self._drop_duplicates(prepared)
        if deduped is None:
            return  # stop requested during a dedupe backoff: nothing of the batch is written
        prepared = deduped
        poisoned = await self._write_history(prepared)
        if poisoned is None:
            return  # stop requested during a history backoff: the batch is not committed
        # A stop from here on lets the batch finish (no new poll) for at most stop_finish_budget_s:
        # its documents are written, so finishing its live writes avoids duplicate documents on
        # redelivery. A live-store backoff still ends at once on a stop. Whatever is left is not
        # marked pending, so it is redelivered (duplicate documents, never a gap).
        stop_seen: float | None = None
        for index, item in enumerate(prepared):
            now = self._monotonic()
            if now - started >= self._options.batch_deadline_s:
                await self._rewind([p.record for p in prepared[index:]])
                return
            if self._stop.is_set():
                stop_seen = now if stop_seen is None else stop_seen
                if now - stop_seen >= self._options.stop_finish_budget_s:
                    _log.info(
                        "stop: finish budget spent, the rest of the batch is left uncommitted",
                        extra={"fields": {"records_left": len(prepared) - index}},
                    )
                    return
            failure = poisoned.get(index)
            if failure is not None:
                self._halt_on_rejected_document(item.record, failure)
            outcome = await self._apply_with_retry(item)
            if outcome is None:
                return  # stop requested during a store backoff
            record = item.record
            self.counts[outcome] += 1
            self._pending[(record.topic, record.partition)] = record.offset + 1
            self._since_commit += 1
            if self._commit_due():
                await self._commit()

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
        (WRONGTYPE: a poison record). Returns None when a stop came during a backoff."""
        result = list(prepared)
        # The distinct scopes of the batch, in order (dict: insertion-ordered, O(1) membership).
        keys = list(dict.fromkeys(k for k in map(_mark_key, prepared) if k is not None))
        if not keys:
            return result
        digests = await self._stored_digests_with_retry(keys)
        if digests is None:
            return None
        reference: dict[MarkKey, str] = {k: d for k, d in zip(keys, digests, strict=True) if d}
        for index, item in enumerate(prepared):
            key = _mark_key(item)
            if key is None or item.update is None:
                continue  # invalid or ignored: nothing will be written, nothing to check
            digest = event_digest(item.update)
            known = reference.get(key)
            if known is None:
                reference[key] = digest  # the first copy of the batch sets the reference
            elif known == digest:
                result[index] = _duplicate(item)
            else:
                self.id_collisions += 1
                _log.warning(
                    "event_id collision: same robot and event_id, other content; processed",
                    extra={"fields": _where(item.record)},
                )
        duplicates = sum(1 for item in result if item.outcome is Outcome.DUPLICATE)
        if duplicates:
            _log.info(
                "duplicate records skipped",
                extra={"fields": {"records": duplicates, "batch_records": len(result)}},
            )
        return result

    async def _stored_digests_with_retry(self, keys: list[MarkKey]) -> list[str | None] | None:
        delay = self._options.retry_initial_delay_s
        attempts = self._options.retry_max_attempts
        for attempt in range(1, attempts + 1):
            try:
                digests = await self._processor.stored_digests(keys)
            except StoreUnavailableError as error:
                if attempt == attempts:
                    raise WorkerFatalError(
                        f"dedupe check unavailable after {attempts} attempts: {_cap(str(error))}"
                    ) from error
                _log.warning(
                    "dedupe check unavailable, retrying",
                    extra={
                        "fields": {
                            "attempt": attempt,
                            "max_attempts": attempts,
                            "retry_in_s": delay,
                            "error": _cap(str(error)),
                        }
                    },
                )
                if await self._stopped_within(delay):
                    return None
                delay = min(delay * 2, self._options.retry_max_delay_s)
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
        delay = self._options.retry_initial_delay_s
        attempts = self._options.retry_max_attempts
        for attempt in range(1, attempts + 1):
            if not todo:
                break
            error_text = ""
            try:
                failures = await self._history.insert([documents[i] for i in todo])
            except StoreUnavailableError as error:
                failures = tuple(DocumentFailure(i, None, retryable=True) for i in range(len(todo)))
                error_text = _cap(str(error))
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
            _log.warning(
                "history store unavailable, retrying",
                extra={
                    "fields": {
                        "attempt": attempt,
                        "max_attempts": attempts,
                        "retry_in_s": delay,
                        "documents_left": len(todo),
                        "error_codes": sorted(codes),
                        "error": error_text or "some documents failed with a retryable error",
                    }
                },
            )
            if await self._stopped_within(delay):
                return None
            delay = min(delay * 2, self._options.retry_max_delay_s)
        return rejected

    def _halt_on_rejected_document(self, record: ConsumedRecord, failure: DocumentFailure) -> None:
        """A document the history store refuses for good: a poison record (no DLQ until H4). The
        offsets before it are pending and committed by run(); this one and the rest are not."""
        _log.error(
            "poison record: halting the worker",
            extra={
                "fields": {
                    **_where(record),
                    "error_type": "HistoryDocumentRejected",
                    "error_code": failure.code,
                }
            },
        )
        raise PoisonRecordError(
            f"{record.topic}[{record.partition}]@{record.offset}: "
            f"history document rejected (code {failure.code})"
        )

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

    async def _apply_with_retry(self, prepared: PreparedRecord) -> Outcome | None:
        record = prepared.record
        delay = self._options.retry_initial_delay_s
        attempts = self._options.retry_max_attempts
        for attempt in range(1, attempts + 1):
            try:
                return await self._processor.apply(prepared)
            except StoreUnavailableError as error:
                if attempt == attempts:
                    raise WorkerFatalError(
                        f"live-state store unavailable after {attempts} attempts: {error}"
                    ) from error
                _log.warning(
                    "live-state store unavailable, retrying",
                    extra={
                        "fields": {
                            "attempt": attempt,
                            "max_attempts": attempts,
                            "retry_in_s": delay,
                            "error": _cap(str(error)),
                            "partition": record.partition,
                            "offset": record.offset,
                        }
                    },
                )
                if await self._stopped_within(delay):
                    return None
                delay = min(delay * 2, self._options.retry_max_delay_s)
            except Exception as error:
                # Non-retryable: StoreRejectedError, a ValueError from the store arguments, a bug.
                _log.error(
                    "poison record: halting the worker",
                    extra={
                        "fields": {
                            "topic": record.topic,
                            "partition": record.partition,
                            "offset": record.offset,
                            "error_type": type(error).__name__,
                            "error": _cap(str(error)),
                        }
                    },
                )
                raise PoisonRecordError(
                    f"{record.topic}[{record.partition}]@{record.offset}: "
                    f"{type(error).__name__}: {_cap(str(error))}"
                ) from error
        raise AssertionError("unreachable")  # pragma: no cover

    async def _stopped_within(self, delay_s: float) -> bool:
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
            _log.warning("offset commit failed", extra={"fields": {"error": _cap(str(error))}})
            return
        for key, offset in offsets.items():
            if self._pending.get(key) == offset:
                del self._pending[key]
        if partitions is None:
            self._since_commit = 0
            self._last_commit = self._monotonic()

    async def _on_assign(self, partitions: list[PartitionKey]) -> None:
        self._owned.update(partitions)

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
        _log.info(
            "partitions lost" if lost else "partitions revoked",
            extra={"fields": {"partitions": [f"{t}[{p}]" for t, p in partitions]}},
        )

    def _stats_fields(self) -> dict[str, int]:
        return {
            **{f"records_{o.value}": self.counts[o] for o in Outcome},
            "history_documents": self.history_documents,
            "records_id_collision": self.id_collisions,
        }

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

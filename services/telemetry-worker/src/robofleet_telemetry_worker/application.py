"""Application: prepare and apply records, and the consume loop that commits only after the writes.

Ports (implemented by the adapters, faked in the unit tests):
- `LiveStateStore.apply(update, event_id)`: atomic sequence-guarded write of the live:v1 hash
  that also marks the event done (`dedupe:v1:{robot_id}:{event_id}` = the event's digest, Phase 2
  step H3), in the same atomic step, whatever the guard's verdict. Raises `StoreUnavailableError`
  (retryable), `StoreRejectedError` (caused by the record or its keys: DLQ) or `StoreFatalError`
  (refuses every write: missing rights, a script bug; exit 1).
- `LiveStateStore.stored_digests(marks)` (H3): one pipelined round trip; for each
  (robot_id, event_id), the digest stored by an earlier delivery, or None.
- `HistoryStore.insert(documents)` (Phase 2 step H2): one unordered bulk insert into
  `telemetry.samples`. Returns the documents it did NOT store, each retryable or not; raises
  `StoreUnavailableError` when the whole call failed transiently (nothing is known), or
  `StoreFatalError` when the store refuses every write (credentials, rights): not retryable.
- `DeadLetterPort.send(letters)` (Phase 2 step H4): produce each letter to the DLQ topic and wait
  for its delivery report. Returns the indices of the letters NOT confirmed (retryable), or raises
  `DeadLetterUnavailableError` (nothing confirmed, retryable) or `WorkerFatalError` (the producer
  cannot recover).
- `ConsumerPort`: batches of records, explicit offset commits, rewind, rebalance hooks, and
  (Phase 2 step H5) `caught_up()`: whether every owned partition is read to its high watermark.
- `LivenessStore` (H5): `silent_robots(bound)` reads the `live:v1:last_seen` members whose score is
  at most `bound`; `set_connectivity(...)` moves one robot forward (STALE, OFFLINE) only if its
  score is still the one judged (a fresher heartbeat wins).

Liveness monitor (H5, ADR-0022): `LivenessMonitor` judges, after each complete batch and on its own
cadence, which robots are STALE or OFFLINE on EVENT time (`liveness.LivenessTracker`: the
watermark, the boot-epoch reset, the lag gate, the owned-partition rule, the wall-clock fallback).
The lag is measured right after the poll; the judgement runs after the batch's side effects and
after the commit. It is skipped after a batch that ended early (stop, rewind, backoff): its
records are not all applied. Its errors never reach the DLQ: a Redis outage or a refused read
skips the round (one warning per outage), a refused robot hash skips that robot, and a store that
refuses every call (`StoreFatalError`) stops the worker (exit 1). A lasting outage still halts the
worker through the next batch's live writes (the retry budget below).

The poll batch is the write batch (H2). Per batch, in this order:
1. prepare every record of an owned partition: decode, validate, build the live update and the
   history document (invalid and ignored records end here; an invalid one keeps its reason);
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
import json
import random
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import Enum, StrEnum
from typing import Any, Protocol

from bson import encode as bson_encode
from bson.errors import BSONError
from pydantic import ValidationError

from robofleet_contracts.common_v1_schema import ConnectivityState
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
from .liveness import LivenessTracker
from .logs import correlation_id_var, get_logger

SUPPORTED_MAJOR = 1
# Default of TELEMETRY_MAX_RECORD_BYTES: a record value (and its encoded history document) above
# this size is invalid. A simulator telemetry event is about 1-2 KiB.
DEFAULT_MAX_RECORD_BYTES = 64 * 1024
# MAJOR is bounded: int() raises ValueError above 4300 digits.
_VERSION = re.compile(r"^([0-9]{1,9})[.]([0-9]+)$")
_MAX_ERROR_CHARS = 1000
_MAX_NAMED_RECORDS = 5  # records named in the history-store and DLQ exit messages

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
    # H4: a store refused one of its writes for good; the record went to the DLQ
    REJECTED = "rejected"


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


class _Rewind(Enum):
    """`_apply_with_retry` result: the batch deadline passed before a DLQ send could start."""

    REWIND = "rewind"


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
    """The store refused the write for a reason a retry cannot fix (e.g. WRONGTYPE). `reason` is a
    short code safe to put in a DLQ header (the error code of the reply, never the reply: it names
    keys); the message itself is only logged."""

    def __init__(self, message: str, *, reason: str = "rejected") -> None:
        super().__init__(message)
        self.reason = reason


class StoreFatalError(Exception):
    """A store refuses every write for a reason no retry fixes (authentication, missing rights,
    configuration). Not the record's fault, so never dead-lettered: the worker exits 1."""


class CommitError(Exception):
    """An offset commit failed. Not fatal: the records are redelivered and dedupe by sequence."""


class WorkerFatalError(Exception):
    """The worker cannot go on (retry budget spent); the process exits non-zero and restarts."""


class DeadLetterUnavailableError(Exception):
    """The DLQ cannot take a record right now (retryable, like a store outage)."""


Header = tuple[str, bytes | None]


@dataclass(frozen=True)
class ConsumedRecord:
    topic: str
    partition: int
    offset: int
    value: bytes | None
    # H4: carried unchanged to the DLQ record.
    key: bytes | None = None
    headers: tuple[Header, ...] = ()
    # True when the consumer could not convert the original headers (e.g. a name that is not
    # UTF-8): `headers` is then empty, and the DLQ record says so (`original.headers.dropped`).
    headers_dropped: bool = False


class DeadLetterClass(StrEnum):
    """The `error.class` header of a DLQ record. Every class is non-retryable and caused by the
    record (decision D4): an outage never reaches the DLQ."""

    INVALID_RECORD = "invalid_record"
    HISTORY_DOCUMENT_REJECTED = "history_document_rejected"
    LIVE_WRITE_REJECTED = "live_write_rejected"


@dataclass(frozen=True)
class DeadLetter:
    """A record for the DLQ. `error_message` is built by the worker from safe parts only (its own
    validation reason, a store error code): never the payload, never a server reply."""

    record: ConsumedRecord
    error_class: DeadLetterClass
    error_message: str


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


class DeadLetterPort(Protocol):
    async def send(self, letters: Sequence[DeadLetter]) -> tuple[int, ...]:
        """Produce every letter and wait for its delivery report. Returns the indices of the
        letters NOT confirmed (empty: all are durable in the DLQ topic)."""
        ...

    async def close(self) -> None: ...


class ConnectivityResult(StrEnum):
    """Verdict of the liveness compare-and-set script (Phase 2 step H5)."""

    MOVED = "moved"  # connectivity moved forward to the target
    UNCHANGED = "unchanged"  # already at the target or past it (never moved back)
    FRESHER = "fresher"  # the last_seen score changed since it was read: a heartbeat won
    NO_HASH = "no_hash"  # no live hash for the robot: nothing is created


@dataclass(frozen=True)
class ConnectivityChange:
    result: ConnectivityResult
    previous: str  # the stored connectivity before the call ("" when absent)


class LivenessStore(Protocol):
    """The liveness monitor's port (H5), implemented by the live-state store (single writer)."""

    async def silent_robots(self, max_last_seen_ms: int) -> list[tuple[str, int]]:
        """(robot_id, last_seen score) of every robot heard last at or before the bound. Raises
        StoreUnavailableError, StoreRejectedError (WRONGTYPE) or StoreFatalError."""
        ...

    async def set_connectivity(
        self,
        robot_id: str,
        last_seen_ms: int,
        target: ConnectivityState,
        updated_at: datetime,
    ) -> ConnectivityChange:
        """Move the robot's connectivity forward to `target` (STALE or OFFLINE) only if its
        last_seen score is still `last_seen_ms` (compare-and-set, atomic)."""
        ...


class ConsumerPort(Protocol):
    async def start(self, on_assign: AssignHandler, on_revoke: RevokeHandler) -> None: ...

    async def poll_batch(self) -> list[ConsumedRecord]: ...

    async def caught_up(self) -> bool:
        """True when every owned partition was read up to its high watermark (lag 0, H5)."""
        ...

    async def commit(self, offsets: dict[PartitionKey, int]) -> None:
        """Commit `offsets` (the NEXT offset to read, per partition). Raises CommitError (not fatal,
        committed again later), or the consumer's own error when the client is stuck (fatal)."""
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
    # H4: why the record goes to the DLQ (INVALID or REJECTED), safe to put in a header.
    dead_letter: DeadLetter | None = None


def _mark_key(item: PreparedRecord) -> MarkKey | None:
    """The dedupe scope of a record that will be written; None for an invalid or ignored one."""
    if item.event_id is None or item.document is None or item.update is None:
        return None
    return (item.update.robot_id, item.event_id.lower())


def _duplicate(item: PreparedRecord) -> PreparedRecord:
    """A record already done: terminal, nothing to write (no document, no live update)."""
    return replace(item, outcome=Outcome.DUPLICATE, update=None, document=None)


def _invalid(record: ConsumedRecord, reason: str) -> PreparedRecord:
    letter = DeadLetter(record, DeadLetterClass.INVALID_RECORD, reason)
    return PreparedRecord(record, outcome=Outcome.INVALID, dead_letter=letter)


def _rejected(item: PreparedRecord, error_class: DeadLetterClass, reason: str) -> PreparedRecord:
    """A record a store refused for good: terminal, DLQ, no further write."""
    letter = DeadLetter(item.record, error_class, reason)
    return replace(item, outcome=Outcome.REJECTED, update=None, document=None, dead_letter=letter)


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
            reason = _cap(str(error))
            _log.warning("invalid record", extra={"fields": {**where, "error": reason}})
            return _invalid(record, reason)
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
            _log.warning("invalid record", extra={"fields": {**where, "error": reason}})
            return _invalid(record, reason)
        finally:
            correlation_id_var.reset(token)
        if document_bytes > self._max_record_bytes:
            _log.warning(
                "invalid record",
                extra={
                    "fields": {
                        **where,
                        "error": "history document too large",
                        "size_bytes": document_bytes,
                        "max_bytes": self._max_record_bytes,
                    }
                },
            )
            return _invalid(
                record,
                f"history document of {document_bytes} bytes exceeds the"
                f" {self._max_record_bytes}-byte limit",
            )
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
        StoreUnavailableError (retryable) and StoreRejectedError (DLQ) propagate."""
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
        except (ValueError, RecursionError) as error:
            # ValueError includes UnicodeDecodeError. RecursionError: nested too deeply.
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
    # Store or DLQ outage: exponential backoff, bounded, the same for the dedupe check and the
    # history insert of a batch, the DLQ send, and the live write of one record (`retry_delay`).
    # Each wait is 200 ms x 2^n plus up to `retry_jitter_ratio` of itself (H4, ADR-0006: spreads
    # the retries of several workers), capped at 5 s. The default budget is 7 waits (at most
    # 0.3 + 0.6 + 1.2 + 2.4 + 4.8 + 5 + 5 = 19.3 s) plus up to 8 timeouts (5 s for Redis and
    # MongoDB; 5 s delivery timeout + 1 s margin for the DLQ), so about 60 s, or 67 s for the DLQ,
    # at worst. A batch can hold many slow records, so it is bounded by `batch_deadline_s` instead.
    retry_initial_delay_s: float = 0.2
    retry_max_delay_s: float = 5.0
    retry_max_attempts: int = 8
    retry_jitter_ratio: float = 0.5
    # Per-batch deadline, counted from the start of the batch (so the history insert is inside it)
    # and checked between live writes, and again before a rejected live write's DLQ send: past it,
    # the rest of the batch is rewound and the loop goes back to consume(). Worst case between two
    # consume() calls (and two health beats): the deadline + one retry chain, the longest being the
    # DLQ's (150 + 67 = 217 s); the chains before the live writes (dedupe 60 + insert 60 + DLQ 67 =
    # 187 s) end with an immediate rewind once past the deadline. The liveness monitor (H5) adds,
    # per iteration, the lag query `caught_up()` before the batch (local calls plus at most ONE
    # OffsetFetch, `lag_query_timeout_s` = 5 s) and, only when the iteration so far took under
    # `LivenessMonitor.stall_after_s` (1 s), one round after it (one ZRANGEBYSCORE, then moves
    # until its 2 s budget, one call in flight: at most about 7 s with the 5 s Redis timeout).
    # Worst case: max(0.2 s poll + 5 + 217, 1 + 7) = about 222 s, plus ONE commit of at most 60 s
    # (`kafka_consumer.CALL_DEADLINE_S`, past it the worker exits) = about 282 s, or 287 s for the
    # health file, touched at most every 5 s. Only one: the deadline is checked before each record,
    # and a failed commit restarts the commit cadence, so no second one follows it directly. It
    # stays under the consumer's max.poll.interval.ms (300 s), so the group never evicts a worker
    # slowly working through an outage. It is over the liveness probe's 240 s (Helm
    # `healthMaxAgeSeconds.liveness`), but the kubelet restarts the pod at the third failure in a
    # row, 30 s apart, so not before 300 s. A poll has its own 60 s (it runs the commit of a
    # revoke), so the health file is touched before and after it. The idle probe (about 10 s) runs
    # only when a poll returned nothing, so it never adds to a batch.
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


def retry_delay(attempt: int, options: WorkerOptions, rand: Callable[[], float]) -> float:
    """The wait after failed attempt `attempt` (1-based): 200 ms x 2^(attempt-1) by default, plus
    up to `retry_jitter_ratio` of itself (`rand()` in [0, 1)), never above `retry_max_delay_s`."""
    exponent = min(attempt - 1, 32)  # past the cap anyway; keeps the float small
    base = min(options.retry_initial_delay_s * 2.0**exponent, options.retry_max_delay_s)
    return min(base * (1 + options.retry_jitter_ratio * rand()), options.retry_max_delay_s)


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
            extra={"fields": {"error_type": kind, "error": _cap(str(error))}},
        )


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
            prepared[index] = _rejected(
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
        attempts = self._options.retry_max_attempts
        for attempt in range(1, attempts + 1):
            try:
                digests = await self._processor.stored_digests(keys)
            except StoreUnavailableError as error:
                if attempt == attempts:
                    raise WorkerFatalError(
                        f"dedupe check unavailable after {attempts} attempts: {_cap(str(error))}"
                    ) from error
                delay = retry_delay(attempt, self._options, self._rand)
                _log.warning(
                    "dedupe check unavailable, retrying",
                    extra={
                        "fields": {
                            "attempt": attempt,
                            "max_attempts": attempts,
                            "retry_in_s": round(delay, 3),
                            "error": _cap(str(error)),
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
                error_text = _cap(str(error))
            failed_set = set(failed)
            for index, letter in enumerate(todo):
                if index not in failed_set:
                    self.dead_letters += 1
                    _log.info(
                        "record sent to the DLQ",
                        extra={
                            "fields": {
                                **_where(letter.record),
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
                            "error": _cap(str(error)),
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
                            **_where(record),
                            "error_type": type(error).__name__,
                            "error": _cap(str(error)),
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
                    extra={"fields": {**_where(record), "error": _cap(str(error))}},
                )
                raise
            except Exception as error:
                # A bug (an argument check, an unexpected exception): not the record's fault, so
                # never dead-lettered. Halt; run() commits what came before. The class only: the
                # text could quote a server reply or a payload.
                _log.error(
                    "unexpected error while applying a record: halting the worker",
                    extra={"fields": {**_where(record), "error_type": type(error).__name__}},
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
            _log.warning("offset commit failed", extra={"fields": {"error": _cap(str(error))}})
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

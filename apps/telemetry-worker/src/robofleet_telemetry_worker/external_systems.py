"""What the worker needs from Kafka, Redis and MongoDB: the records, the errors, the interfaces.

The worker knows only these interfaces. `kafka_consumer.py`, `redis_store.py`, `mongo_store.py` and
`rejected_messages.py` implement them for real; the unit tests give fakes.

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
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from robofleet_contracts.common_v1_schema import ConnectivityState

from .live_state_update import HistoryDocument, LiveUpdate

PartitionKey = tuple[str, int]
"""(topic, partition)."""
MarkKey = tuple[str, str]
"""(robot_id, lower-case event_id): what a dedupe mark is scoped to (H3)."""
AssignHandler = Callable[[list[PartitionKey]], Awaitable[None]]
"""Called with the partitions this member now owns."""
RevokeHandler = Callable[[list[PartitionKey], bool], Awaitable[None]]
"""Called with the partitions going away and `lost` (True: ownership already gone)."""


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

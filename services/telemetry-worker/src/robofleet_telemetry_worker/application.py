"""Application: process one record, and the consume loop that commits only after the writes.

Ports (implemented by the adapters, faked in the unit tests):
- `LiveStateStore.apply(update)`: atomic sequence-guarded write of the live:v1 hash. Raises
  `StoreUnavailableError` (retryable) or `StoreRejectedError` (deterministic, not retryable).
- `ConsumerPort`: batches of records, explicit offset commits, rewind, rebalance hooks.

Error classification (ADR-0006):
- invalid record (undecodable, unsupported MAJOR, schema-invalid, non-finite number): logged with
  the error, never the payload, and SKIPPED. Its offset advances like any other terminal outcome.
  Phase 1 limitation: there is no DLQ yet (Phase 2), so the record is only in the logs.
- unknown event type: ignored (the topic may carry future event types).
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
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol

from pydantic import ValidationError

from robofleet_contracts.events.robot_heartbeat_received_v1_schema import RobotHeartbeatReceived
from robofleet_contracts.events.robot_telemetry_received_v1_schema import RobotTelemetryReceived

from .domain import LiveUpdate, from_heartbeat, from_telemetry
from .logs import correlation_id_var, get_logger

SUPPORTED_MAJOR = 1
_VERSION = re.compile(r"^([0-9]+)[.]([0-9]+)$")
_MAX_ERROR_CHARS = 1000

PartitionKey = tuple[str, int]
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


class LiveStateStore(Protocol):
    async def apply(self, update: LiveUpdate) -> WriteResult:
        """APPLIED if written; a STALE* result if the sequence guard refused it."""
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


class RecordProcessor:
    """Decode -> envelope check -> Pydantic validation -> domain mapping -> store."""

    def __init__(self, store: LiveStateStore, clock: Clock = _utc_now) -> None:
        self._store = store
        self._clock = clock

    async def process(self, record: ConsumedRecord) -> Outcome:
        where = {"topic": record.topic, "partition": record.partition, "offset": record.offset}
        try:
            event = self._decode(record.value)
        except _Invalid as error:
            _log.warning(
                "invalid record skipped", extra={"fields": {**where, "error": _cap(str(error))}}
            )
            return Outcome.INVALID
        if event is None:
            _log.debug("record ignored: event type not handled", extra={"fields": where})
            return Outcome.IGNORED

        token = correlation_id_var.set(event.correlation_id.root)
        try:
            try:
                update = (
                    from_telemetry(event, self._clock())
                    if isinstance(event, RobotTelemetryReceived)
                    else from_heartbeat(event, self._clock())
                )
            except ValueError as error:  # non-finite number, calendar-invalid date
                _log.warning(
                    "invalid record skipped",
                    extra={"fields": {**where, "error": _cap(str(error))}},
                )
                return Outcome.INVALID
            # StoreUnavailableError (retryable) and StoreRejectedError (poison) propagate.
            result = await self._store.apply(update)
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
                        "event_type": event.event_type,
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
    def _decode(value: bytes | None) -> RobotTelemetryReceived | RobotHeartbeatReceived | None:
        """The validated event, None for an event type this worker does not handle, or _Invalid."""
        if not value:
            raise _Invalid("empty record value")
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
    # Store outage, per record: exponential backoff, bounded. The default budget is 7 waits
    # (0.2 + 0.4 + 0.8 + 1.6 + 3.2 + 5 + 5 = 16.2 s) plus up to 8 socket timeouts of 5 s, so about
    # 56 s for one record at worst. A batch can hold many slow records, so it is bounded by
    # `batch_deadline_s` instead (see below).
    retry_initial_delay_s: float = 0.2
    retry_max_delay_s: float = 5.0
    retry_max_attempts: int = 8
    # Per-batch deadline, checked between records: past it, the rest of the batch is rewound and
    # the loop goes back to consume(). Worst case between two consume() calls: deadline + one
    # record (150 + 56 s), under the consumer's max.poll.interval.ms (300 s, default = half of it),
    # so the group never evicts a worker that is slowly working through a Redis outage.
    batch_deadline_s: float = 150.0
    # Minimum time between two touches of the health file.
    health_interval_s: float = 5.0


class TelemetryWorker:
    """The consume loop. One task: records are processed in order, one at a time, so every
    offset in `_pending` belongs to a record whose store write already succeeded."""

    def __init__(
        self,
        consumer: ConsumerPort,
        processor: RecordProcessor,
        *,
        stop: asyncio.Event,
        options: WorkerOptions | None = None,
        health: HealthSignal | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._consumer = consumer
        self._processor = processor
        self._stop = stop
        self._options = options or WorkerOptions()
        self._health = health
        self._monotonic = monotonic
        self._pending: dict[PartitionKey, int] = {}
        self._owned: set[PartitionKey] = set()
        self._since_commit = 0
        self._last_commit = monotonic()
        self._last_beat: float | None = None
        self.counts: Counter[Outcome] = Counter()

    def request_stop(self) -> None:
        self._stop.set()

    @property
    def owned(self) -> frozenset[PartitionKey]:
        """The partitions currently assigned to this member."""
        return frozenset(self._owned)

    async def run(self) -> None:
        """Consume until a stop is requested. Raises WorkerFatalError on a lasting store outage,
        PoisonRecordError on a non-retryable record error (both after committing what was
        written), or the consumer's error."""
        await self._consumer.start(self._on_assign, self._on_revoke)
        _log.info("worker started")
        try:
            while not self._stop.is_set():
                await self._beat()
                await self._handle_batch(await self._consumer.poll_batch())
                if self._commit_due():
                    await self._commit()
        finally:
            # Shutdown or crash: commit what was written (never more), then report.
            await self._commit()
            if self._health is not None:
                await self._health.clear()
            _log.info(
                "worker stopped",
                extra={"fields": {f"records_{o.value}": self.counts[o] for o in Outcome}},
            )

    # --- internals -----------------------------------------------------------------------------

    async def _handle_batch(self, records: list[ConsumedRecord]) -> None:
        started = self._monotonic()
        for index, record in enumerate(records):
            if self._stop.is_set():
                return  # shutting down: the rest is not committed, the next owner reads it
            if self._monotonic() - started >= self._options.batch_deadline_s:
                await self._rewind(records[index:])
                return
            key = (record.topic, record.partition)
            if key not in self._owned:
                # Fetched before a revoke: no longer ours, its new owner reads it.
                _log.debug(
                    "record of a partition not owned skipped",
                    extra={"fields": {"partition": record.partition, "offset": record.offset}},
                )
                continue
            outcome = await self._process_with_retry(record)
            if outcome is None:
                return  # stop requested during a store backoff
            self.counts[outcome] += 1
            self._pending[key] = record.offset + 1
            self._since_commit += 1
            if self._commit_due():
                await self._commit()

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

    async def _process_with_retry(self, record: ConsumedRecord) -> Outcome | None:
        delay = self._options.retry_initial_delay_s
        attempts = self._options.retry_max_attempts
        for attempt in range(1, attempts + 1):
            try:
                return await self._processor.process(record)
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

    async def _beat(self) -> None:
        if self._health is None:
            return
        now = self._monotonic()
        if self._last_beat is None or now - self._last_beat >= self._options.health_interval_s:
            await self._health.beat()
            self._last_beat = now

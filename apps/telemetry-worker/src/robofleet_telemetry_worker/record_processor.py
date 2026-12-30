"""One record: decode it, validate it, prepare what will be written, then write its live state.

Which record is refused, ignored or sent to the DLQ, and why: `consume_loop.py`.
"""

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from bson import encode as bson_encode
from bson.errors import BSONError
from pydantic import ValidationError

from robofleet_contracts.events.robot_heartbeat_received_v1_schema import RobotHeartbeatReceived
from robofleet_contracts.events.robot_telemetry_received_v1_schema import RobotTelemetryReceived

from .external_systems import (
    ConsumedRecord,
    DeadLetter,
    DeadLetterClass,
    LiveStateStore,
    MarkKey,
    WriteResult,
)
from .live_state_update import (
    HistoryDocument,
    LiveUpdate,
    NonFiniteNumberError,
    from_heartbeat,
    from_telemetry,
    history_document,
)
from .logs import correlation_id_var, get_logger

Clock = Callable[[], datetime]

_log = get_logger("worker")


def _utc_now() -> datetime:
    return datetime.now(UTC)


SUPPORTED_MAJOR = 1
# Default of TELEMETRY_MAX_RECORD_BYTES: a record value (and its encoded history document) above
# this size is invalid. A simulator telemetry event is about 1-2 KiB.
DEFAULT_MAX_RECORD_BYTES = 64 * 1024
# MAJOR is bounded: int() raises ValueError above 4300 digits.
_VERSION = re.compile(r"^([0-9]{1,9})[.]([0-9]+)$")
_MAX_ERROR_CHARS = 1000


class Outcome(StrEnum):
    APPLIED = "applied"
    STALE = "stale"  # guard: (boot_epoch, sequence) not newer than the stored pair
    INVALID = "invalid"
    IGNORED = "ignored"
    # H3: event_id already marked done, or repeated within the batch: nothing written
    DUPLICATE = "duplicate"
    # H4: a store refused one of its writes for good; the record went to the DLQ
    REJECTED = "rejected"


_APPLIED = frozenset({WriteResult.APPLIED, WriteResult.APPLIED_NEW_EPOCH})
_INFO_LOGS = {
    WriteResult.APPLIED_NEW_EPOCH: "newer producer boot epoch: producer restart, sequence restarts",
    WriteResult.STALE_OLD_EPOCH: "event refused: older producer boot epoch than the stored one",
    WriteResult.STALE_NEWER_EVENT_TIME: (
        "stale sequence with a newer event time in the same boot epoch: producer counter reset?"
    ),
}


class _Invalid(Exception):
    """Internal: the record is invalid; the message is safe to log (no payload)."""


def shorten(text: str) -> str:
    return text if len(text) <= _MAX_ERROR_CHARS else text[: _MAX_ERROR_CHARS - 3] + "..."


def _validation_summary(error: ValidationError) -> str:
    # include_input=False: the default message echoes `input_value`, i.e. the untrusted payload.
    details = error.errors(include_input=False, include_url=False, include_context=False)
    parts = [f"{'.'.join(str(loc) for loc in item['loc'])}: {item['msg']}" for item in details]
    return shorten("; ".join(parts))


_Model = type[RobotTelemetryReceived] | type[RobotHeartbeatReceived]
_HANDLED: dict[str, _Model] = {
    "robot.telemetry.received": RobotTelemetryReceived,
    "robot.heartbeat.received": RobotHeartbeatReceived,
}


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


def mark_key(item: PreparedRecord) -> MarkKey | None:
    """The dedupe scope of a record that will be written; None for an invalid or ignored one."""
    if item.event_id is None or item.document is None or item.update is None:
        return None
    return (item.update.robot_id, item.event_id.lower())


def as_duplicate(item: PreparedRecord) -> PreparedRecord:
    """A record already done: terminal, nothing to write (no document, no live update)."""
    return replace(item, outcome=Outcome.DUPLICATE, update=None, document=None)


def _invalid(record: ConsumedRecord, reason: str) -> PreparedRecord:
    letter = DeadLetter(record, DeadLetterClass.INVALID_RECORD, reason)
    return PreparedRecord(record, outcome=Outcome.INVALID, dead_letter=letter)


def as_rejected(item: PreparedRecord, error_class: DeadLetterClass, reason: str) -> PreparedRecord:
    """A record a store refused for good: terminal, DLQ, no further write."""
    letter = DeadLetter(item.record, error_class, reason)
    return replace(item, outcome=Outcome.REJECTED, update=None, document=None, dead_letter=letter)


def position_of(record: ConsumedRecord) -> dict[str, Any]:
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
        where = position_of(record)
        try:
            event = self._decode(record.value, self._max_record_bytes)
        except _Invalid as error:
            reason = shorten(str(error))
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
                shorten(str(error))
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
        where = position_of(prepared.record)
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

"""Test helpers for the telemetry worker: fixture-based events and in-memory port fakes.

The module name is unique across the workspace on purpose: every Python test folder is imported in
pytest's prepend mode (no `__init__.py`), so two helpers with the same name would collide.
"""

import asyncio
import copy
import json
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from robofleet_contracts.common_v1_schema import ConnectivityState
from robofleet_telemetry_worker.external_systems import (
    AssignHandler,
    CommitError,
    ConnectivityChange,
    ConnectivityResult,
    ConsumedRecord,
    DeadLetter,
    DeadLetterUnavailableError,
    DocumentFailure,
    MarkKey,
    PartitionKey,
    RevokeHandler,
    StoreRejectedError,
    StoreUnavailableError,
    WriteResult,
)
from robofleet_telemetry_worker.live_state_update import (
    HistoryDocument,
    LiveUpdate,
    epoch_ms,
    event_digest,
)

EXAMPLES = Path(__file__).resolve().parents[3] / "packages" / "event-contracts" / "examples"
TOPIC = "robot.telemetry.v1"


def _fixture(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((EXAMPLES / "valid" / name).read_text(encoding="utf-8"))
    return data


_TELEMETRY = _fixture("robot.telemetry.received.json")
_HEARTBEAT = _fixture("robot.heartbeat.received.json")


def _build(
    base: dict[str, Any],
    drop: Sequence[str],
    envelope: dict[str, Any] | None,
    payload: dict[str, Any],
) -> bytes:
    event = copy.deepcopy(base)
    event["payload"].update(payload)
    for name in drop:
        event["payload"].pop(name, None)
    # A fresh event_id per call (each call is a new event, H3 dedupes on it); a byte-identical
    # replay (the same bytes sent twice) keeps its id. An envelope override wins.
    event["event_id"] = str(uuid.uuid4())
    if envelope:
        event.update(envelope)
    if "robot_id" in payload and not (envelope and "aggregate_id" in envelope):
        event["aggregate_id"] = payload["robot_id"]
    return json.dumps(event, separators=(",", ":")).encode()


def telemetry_event(
    *, drop: Sequence[str] = (), envelope: dict[str, Any] | None = None, **payload: Any
) -> bytes:
    """The telemetry golden fixture as compact JSON bytes, with payload/envelope overrides."""
    return _build(_TELEMETRY, drop, envelope, payload)


def heartbeat_event(
    *, drop: Sequence[str] = (), envelope: dict[str, Any] | None = None, **payload: Any
) -> bytes:
    """The heartbeat golden fixture as compact JSON bytes, with payload/envelope overrides."""
    return _build(_HEARTBEAT, drop, envelope, payload)


def fixed_now() -> datetime:
    return datetime(2026, 12, 6, 11, 30, 0, 262000, tzinfo=UTC)


class FakeStore:
    """In-memory LiveStateStore with the same (boot_epoch, sequence) guard as the Lua script."""

    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.last_seen: dict[str, int] = {}
        self.applied: list[LiveUpdate] = []
        self.seen: list[tuple[str, int]] = []  # (robot_id, sequence) of every successful call
        self.fail_next = 0  # number of upcoming apply() calls that raise
        self.fail_sequences: set[int] = set()  # updates with these sequences always raise
        self.reject_sequences: set[int] = set()  # these raise StoreRejectedError (DLQ)
        self.on_apply: Callable[[LiveUpdate], None] | None = None  # e.g. to advance a fake clock
        self.calls = 0
        self.called = asyncio.Event()  # set on the first apply() call
        self.closed = False
        # Dedupe (H3): (robot_id, lower-case event_id) -> digest, set by apply (first writer
        # wins, like the Lua script's SET NX), the marks each stored_digests() call was asked
        # about, and upcoming calls that fail.
        self.marks: dict[MarkKey, str] = {}
        self.dedupe_calls: list[list[MarkKey]] = []
        self.fail_dedupe_next = 0
        # Liveness (H5): the bounds read, the compare-and-set calls, failures and a race hook.
        self.range_calls: list[int] = []
        self.connectivity_calls: list[tuple[str, int, ConnectivityState]] = []
        self.fail_liveness_next = 0
        self.reject_connectivity: set[str] = set()
        self.after_silent_robots: Callable[[], None] | None = None

    def marked_ids(self) -> set[str]:
        return {event_id for _robot, event_id in self.marks}

    async def stored_digests(self, marks: Sequence[MarkKey]) -> list[str | None]:
        self.dedupe_calls.append(list(marks))
        if self.fail_dedupe_next:
            self.fail_dedupe_next -= 1
            raise StoreUnavailableError("fake dedupe check down")
        return [self.marks.get(mark) for mark in marks]

    async def apply(self, update: LiveUpdate, event_id: str) -> WriteResult:
        self.calls += 1
        self.called.set()
        if self.on_apply is not None:
            self.on_apply(update)
        if update.sequence in self.reject_sequences:
            raise StoreRejectedError("WRONGTYPE fake", reason="WRONGTYPE")
        if self.fail_next or update.sequence in self.fail_sequences:
            self.fail_next = max(0, self.fail_next - 1)
            raise StoreUnavailableError("fake store down")
        self.seen.append((update.robot_id, update.sequence))  # written or refused by the guard
        # Like the script: marked on every verdict, stale ones included; NX keeps the first value.
        self.marks.setdefault((update.robot_id, event_id.lower()), event_digest(update))
        current = self.hashes.setdefault(update.robot_id, {})
        stored = current.get("last_sequence")
        result = WriteResult.APPLIED
        if stored is not None:
            # Same (boot_epoch, sequence) guard as the Lua script (ADR-0018); absent epoch = 0.
            stored_epoch = int(current.get("last_boot_epoch", "0"))
            if update.boot_epoch > stored_epoch:
                result = WriteResult.APPLIED_NEW_EPOCH
            elif update.boot_epoch < stored_epoch:
                return WriteResult.STALE_OLD_EPOCH
            elif update.sequence <= int(stored):
                seen = current.get("last_seen_at")
                if seen and update.occurred_at_ms > epoch_ms(seen):
                    return WriteResult.STALE_NEWER_EVENT_TIME
                return WriteResult.STALE
        # Like the Lua script: the guarded values are written from the update, not set_fields.
        current["last_sequence"] = str(update.sequence)
        current["last_boot_epoch"] = str(update.boot_epoch)
        current.update(update.set_fields)
        for name in update.delete_fields:
            current.pop(name, None)
        if result is WriteResult.APPLIED_NEW_EPOCH:
            self.last_seen.pop(update.robot_id, None)  # a new epoch drops the old score
        if update.last_seen_score_ms is not None:
            previous = self.last_seen.get(update.robot_id, update.last_seen_score_ms)
            self.last_seen[update.robot_id] = max(previous, update.last_seen_score_ms)
        self.applied.append(update)
        return result

    # --- liveness (H5): the same compare-and-set rules as SET_CONNECTIVITY_LUA ---------------

    async def silent_robots(self, max_last_seen_ms: int) -> list[tuple[str, int]]:
        self.range_calls.append(max_last_seen_ms)
        if self.fail_liveness_next:
            self.fail_liveness_next -= 1
            raise StoreUnavailableError("fake liveness read down")
        found = sorted(
            (pair for pair in self.last_seen.items() if pair[1] <= max_last_seen_ms),
            key=lambda pair: (pair[1], pair[0]),
        )
        if self.after_silent_robots is not None:
            self.after_silent_robots()  # e.g. a heartbeat applied between the read and the CAS
        return found

    async def set_connectivity(
        self,
        robot_id: str,
        last_seen_ms: int,
        target: ConnectivityState,
        updated_at: datetime,
    ) -> ConnectivityChange:
        self.connectivity_calls.append((robot_id, last_seen_ms, target))
        if robot_id in self.reject_connectivity:
            raise StoreRejectedError("WRONGTYPE fake hash", reason="WRONGTYPE")
        if self.last_seen.get(robot_id) != last_seen_ms:
            return ConnectivityChange(ConnectivityResult.FRESHER, "")
        current = self.hashes.get(robot_id)
        if current is None or "last_sequence" not in current:
            return ConnectivityChange(ConnectivityResult.NO_HASH, "")
        previous = current.get("connectivity", "")
        if _RANK.get(previous, 0) >= _RANK[target.value]:
            return ConnectivityChange(ConnectivityResult.UNCHANGED, previous)
        current["connectivity"] = target.value
        current["updated_at"] = updated_at.isoformat()
        return ConnectivityChange(ConnectivityResult.MOVED, previous)

    async def close(self) -> None:
        self.closed = True


_RANK = {"UNKNOWN": 0, "ONLINE": 0, "STALE": 1, "OFFLINE": 2}


class FakeHistory:
    """In-memory HistoryStore: keeps the documents it accepted; can fail the whole call, fail some
    documents retryably a number of times, or reject some for good (by payload sequence)."""

    def __init__(self) -> None:
        self.documents: list[HistoryDocument] = []
        self.batches: list[int] = []  # size of each insert() call
        self.fail_next = 0  # upcoming insert() calls that raise StoreUnavailableError
        self.fatal: Exception | None = None  # raised by every insert() call when set
        self.flaky: dict[int, int] = {}  # sequence -> how many more times it fails (retryable)
        self.reject_sequences: set[int] = set()  # never stored, non-retryable
        self.on_insert: Callable[[Sequence[HistoryDocument]], None] | None = None
        self.called = asyncio.Event()
        self.closed = False

    @property
    def calls(self) -> int:
        return len(self.batches)

    def stored_event_ids(self) -> list[str]:
        return [doc["event_id"] for doc in self.documents]

    def stored_keys(self) -> list[tuple[str, int]]:
        return [(doc["meta"]["robot_id"], doc["sequence"]) for doc in self.documents]

    async def insert(self, documents: Sequence[HistoryDocument]) -> tuple[DocumentFailure, ...]:
        self.batches.append(len(documents))
        self.called.set()
        if self.on_insert is not None:
            self.on_insert(documents)
        if self.fatal is not None:
            raise self.fatal
        if self.fail_next:
            self.fail_next -= 1
            raise StoreUnavailableError("fake history store down")
        failures: list[DocumentFailure] = []
        for index, document in enumerate(documents):
            sequence = document["sequence"]
            if sequence in self.reject_sequences:
                failures.append(DocumentFailure(index=index, code=121, retryable=False))
            elif self.flaky.get(sequence, 0) > 0:
                self.flaky[sequence] -= 1
                failures.append(DocumentFailure(index=index, code=91, retryable=True))
            else:
                self.documents.append(dict(document))
        return tuple(failures)

    async def close(self) -> None:
        self.closed = True


class FakeConsumer:
    """ConsumerPort fake: serves scripted batches, records commits and rewinds, can trigger a
    revoke. At start it assigns every partition its batches use (or `assigned`, if given)."""

    def __init__(
        self,
        batches: list[list[ConsumedRecord]],
        assigned: list[PartitionKey] | None = None,
    ) -> None:
        self.batches = list(batches)
        self.assigned = (
            assigned
            if assigned is not None
            else sorted({(r.topic, r.partition) for batch in batches for r in batch})
        )
        self.rewinds: list[dict[PartitionKey, int]] = []
        self.commits: list[dict[PartitionKey, int]] = []
        self.closed = False
        self.fail_commits = 0
        self.on_empty: asyncio.Event | None = None  # set when the script runs out
        # poll index -> async hook run before that poll is served (e.g. to fire a revoke)
        self.before_batch: dict[int, Callable[[], Awaitable[None]]] = {}
        self.revoke_handler: RevokeHandler | None = None
        # Called with the offsets just before a commit is recorded (e.g. to check an invariant).
        self.on_commit: Callable[[dict[PartitionKey, int]], None] | None = None
        # H5: answers of caught_up(), in order, then the default.
        self.caught_up_script: list[bool] = []
        self.caught_up_default = True
        self.lag_checks = 0
        self._served = 0

    async def start(self, on_assign: AssignHandler, on_revoke: RevokeHandler) -> None:
        self.revoke_handler = on_revoke
        await on_assign(list(self.assigned))

    async def poll_batch(self) -> list[ConsumedRecord]:
        hook = self.before_batch.get(self._served)
        if hook is not None:
            await hook()
        self._served += 1
        if self.batches:
            return self.batches.pop(0)
        if self.on_empty is not None:
            self.on_empty.set()
        await asyncio.sleep(0)
        return []

    async def commit(self, offsets: dict[PartitionKey, int]) -> None:
        if self.fail_commits:
            self.fail_commits -= 1
            raise CommitError("fake commit failure")
        if self.on_commit is not None:
            self.on_commit(dict(offsets))
        self.commits.append(dict(offsets))

    async def rewind(self, positions: dict[PartitionKey, int]) -> None:
        self.rewinds.append(dict(positions))

    async def caught_up(self) -> bool:
        """H5: the scripted lag answer of each measured poll, then `caught_up_default`."""
        self.lag_checks += 1
        if self.caught_up_script:
            return self.caught_up_script.pop(0)
        return self.caught_up_default

    async def close(self) -> None:
        self.closed = True


class FakeDeadLetters:
    """In-memory DeadLetterPort: keeps the letters it "delivered"; can fail whole calls, or leave
    the letters of some offsets undelivered a number of times."""

    def __init__(self) -> None:
        self.letters: list[DeadLetter] = []
        self.calls: list[int] = []  # size of each send() call
        self.fail_next = 0  # upcoming send() calls that raise DeadLetterUnavailableError
        self.undelivered: dict[int, int] = {}  # record offset -> how many more times it fails
        self.on_send: Callable[[Sequence[DeadLetter]], None] | None = None
        self.closed = False

    def offsets(self) -> list[int]:
        return [letter.record.offset for letter in self.letters]

    async def send(self, letters: Sequence[DeadLetter]) -> tuple[int, ...]:
        self.calls.append(len(letters))
        if self.on_send is not None:
            self.on_send(letters)
        if self.fail_next:
            self.fail_next -= 1
            raise DeadLetterUnavailableError("fake dlq down")
        failed: list[int] = []
        for index, letter in enumerate(letters):
            offset = letter.record.offset
            if self.undelivered.get(offset, 0) > 0:
                self.undelivered[offset] -= 1
                failed.append(index)
            else:
                self.letters.append(letter)
        return tuple(failed)

    async def close(self) -> None:
        self.closed = True


def record(
    value: bytes | None,
    offset: int,
    partition: int = 0,
    *,
    key: bytes | None = None,
    headers: tuple[tuple[str, bytes | None], ...] = (),
) -> ConsumedRecord:
    return ConsumedRecord(
        topic=TOPIC, partition=partition, offset=offset, value=value, key=key, headers=headers
    )

"""MongoDB adapter of HistoryStore: one unordered `insert_many` per poll batch into the time-series
collection `telemetry.samples` (Phase 2 step H2; the worker is its single writer, ADR-0007).

PyMongo's native asyncio client (`AsyncMongoClient`, pymongo 4.20; never a blocking call on the
event loop). It logs in as `telemetry_writer`, the insert-only user that `robofleet-telemetry-
worker-db` creates (role `telemetry_samples_writer`: the `insert` action on telemetry.samples,
nothing else). The URL carries no credentials (validated in config.py, the same rule as
REDIS_URL): the password is passed apart, so the URL can be logged.

Client settings:
- server selection, connect and socket timeouts of 5 s, like the Redis client, so one attempt is
  bounded and the worker's retry budget (worker_options.WorkerOptions) holds;
- `retryWrites=False`, `retryReads=False`: the worker's bounded backoff is the only retry layer
  (a standalone mongod ignores retryable writes anyway; a replica set would not);
- write concern `j: true`: a document counts as stored only once it is in the on-disk journal, so
  a mongod crash after the offset commit cannot lose it (with `w: 1` alone, up to the journal
  commit interval, 100 ms by default, could be lost: a gap). It costs one journal flush per batch.

Error classification (never `str(error)` of an OperationFailure: PyMongo appends the full server
reply, and a bulk reply carries each failed document under `op`, i.e. the untrusted payload; only
the error class and code are passed on):
- `BulkWriteError` (some documents failed): one DocumentFailure per failed document, by index.
  Code 11000 (duplicate key) means the document is already stored, so it is durable. Only the
  codes of PERMANENT_DOCUMENT_CODES reject the document for good (its record goes to the DLQ,
  Phase 2 step H4); every other code, or none, is retryable, so an unknown or transient error
  costs the bounded retry budget and then exit 1, never a record wrongly dead-lettered. A write
  concern error (the batch is written but its durability is not confirmed) makes every other
  document retryable: a duplicate on retry, never a gap.
- connection errors, timeouts, "not primary" and shutdown codes: StoreUnavailableError (retryable).
- authentication or authorization refused (codes 18, 13), or any other server refusal of the whole
  call: StoreFatalError. None of these is the fault of one record that a retry or a DLQ could
  isolate; the worker exits 1. A client-side encoding error (a document BSON cannot encode or too
  large) cannot normally reach this adapter: RecordProcessor.prepare encodes each document first
  and makes such a record invalid. If one still does, it is StoreFatalError too.
"""

from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from bson.errors import BSONError
from pymongo import AsyncMongoClient
from pymongo.errors import (
    BulkWriteError,
    ConnectionFailure,
    NotPrimaryError,
    OperationFailure,
    PyMongoError,
)

from .external_systems import DocumentFailure, StoreFatalError, StoreUnavailableError
from .live_state_update import HistoryDocument

TELEMETRY_DATABASE = "telemetry"
SAMPLES_COLLECTION = "samples"
WRITER_USER = "telemetry_writer"
APP_NAME = "robofleet-telemetry-worker"

DUPLICATE_KEY = 11000
AUTH_CODES = frozenset({13, 18})  # Unauthorized, AuthenticationFailed
# Transient server codes, written out here rather than imported from PyMongo's private helpers:
# the retryable-writes spec's list (not primary, shutdown, network) plus 50 (MaxTimeMSExpired) and
# 112 (WriteConflict).
RETRYABLE_CODES = frozenset(
    {
        6,  # HostUnreachable
        7,  # HostNotFound
        50,  # MaxTimeMSExpired
        89,  # NetworkTimeout
        91,  # ShutdownInProgress
        112,  # WriteConflict
        134,  # ReadConcernMajorityNotAvailableYet
        189,  # PrimarySteppedDown
        262,  # ExceededTimeLimit
        9001,  # SocketException
        10058,  # LegacyNotPrimary
        10107,  # NotWritablePrimary
        11600,  # InterruptedAtShutdown
        11602,  # InterruptedDueToReplStateChange
        13435,  # NotPrimaryNoSecondaryOk
        13436,  # NotPrimaryOrSecondary
    }
)
# Per-document codes that mean "this document can never be stored" (mongo/base/error_codes.yml,
# r8.0.4): 2 BadValue (e.g. a time-series document without a valid time field), 121
# DocumentValidationFailure, 10334 BSONObjectTooLarge. Every other per-document code is retryable.
PERMANENT_DOCUMENT_CODES = frozenset({2, 121, 10334})
_MAX_MESSAGE_CHARS = 300


class SamplesCollectionPort(Protocol):
    async def insert_many(self, documents: Any, ordered: bool = ...) -> Any: ...


class DatabasePort(Protocol):
    def get_collection(self, name: str) -> Any: ...

    async def command(self, command: str) -> Any: ...


class MongoClientPort(Protocol):
    """The part of `AsyncMongoClient` the store uses (injectable for unit tests)."""

    def get_database(self, name: str) -> Any: ...

    async def close(self) -> None: ...


def create_mongo_client(
    url: str, password: str, *, timeout_s: float = 5.0
) -> "AsyncMongoClient[HistoryDocument]":
    """The writer's client. Does no I/O: it connects on the first operation."""
    timeout_ms = int(timeout_s * 1000)
    return AsyncMongoClient(
        url,
        username=WRITER_USER,
        password=password,
        authSource=TELEMETRY_DATABASE,
        serverSelectionTimeoutMS=timeout_ms,
        connectTimeoutMS=timeout_ms,
        socketTimeoutMS=timeout_ms,
        retryWrites=False,
        retryReads=False,
        journal=True,
        appname=APP_NAME,
    )


def _summary(error: PyMongoError | BSONError) -> str:
    """Error class and code only (see the module docstring: never the server reply)."""
    code = error.code if isinstance(error, OperationFailure) else None
    return type(error).__name__ if code is None else f"{type(error).__name__} (code {code})"


def _connection_summary(error: ConnectionFailure) -> str:
    if isinstance(error, NotPrimaryError):
        # Its text carries the server's full reply (PyMongo appends the details): class and code
        # only, like an OperationFailure.
        details = error.details
        code = details.get("code") if isinstance(details, Mapping) else None
        return type(error).__name__ if code is None else f"{type(error).__name__} (code {code})"
    # Any other connection error's text names hosts and the topology, never a document.
    text = str(error)
    if len(text) > _MAX_MESSAGE_CHARS:
        text = text[: _MAX_MESSAGE_CHARS - 3] + "..."
    return f"{type(error).__name__}: {text}"


def _classify(error: PyMongoError | BSONError, action: str) -> Exception:
    """The worker exception for an error of the whole call (not BulkWriteError)."""
    if isinstance(error, ConnectionFailure):  # AutoReconnect, timeouts, not primary, wait queue
        return StoreUnavailableError(f"MongoDB {action}: {_connection_summary(error)}")
    if isinstance(error, OperationFailure):
        if error.code in AUTH_CODES:
            return StoreFatalError(f"MongoDB refused the writer: {_summary(error)}")
        if (
            error.code in RETRYABLE_CODES
            or error.timeout
            or error.has_error_label("RetryableWriteError")
        ):
            return StoreUnavailableError(f"MongoDB {action}: {_summary(error)}")
    return StoreFatalError(f"MongoDB refused the {action}: {_summary(error)}")


def _failures(details: Mapping[str, Any], count: int) -> tuple[DocumentFailure, ...]:
    """Map a bulk error's reply to the documents not stored. Raises StoreUnavailableError when the
    reply cannot be mapped to the batch (then the whole batch is retried)."""
    failed: dict[int, DocumentFailure] = {}
    for item in details.get("writeErrors") or []:
        index, code = item.get("index"), item.get("code")
        if not isinstance(index, int) or not 0 <= index < count:
            raise StoreUnavailableError("MongoDB bulk reply with an unknown document index")
        if code == DUPLICATE_KEY:
            continue  # already stored by an earlier attempt: durable
        code = code if isinstance(code, int) else None
        failed[index] = DocumentFailure(
            index=index, code=code, retryable=code not in PERMANENT_DOCUMENT_CODES
        )
    concern_errors = details.get("writeConcernErrors") or []
    if concern_errors:
        code = concern_errors[-1].get("code")
        code = code if isinstance(code, int) else None
        for index in range(count):
            failed.setdefault(index, DocumentFailure(index=index, code=code, retryable=True))
    return tuple(failed[index] for index in sorted(failed))


class MongoHistoryStore:
    def __init__(self, client: MongoClientPort) -> None:
        self._client = client
        self._database: DatabasePort = client.get_database(TELEMETRY_DATABASE)
        self._samples: SamplesCollectionPort = self._database.get_collection(SAMPLES_COLLECTION)

    async def check(self) -> None:
        """Fail fast at startup: `ping` needs no privilege, but opening the connection logs in, so
        a wrong password or user is caught here. It cannot check that `samples` is a time-series
        collection: that needs listCollections, which the insert-only writer does not have (the
        setup command checks the shape instead)."""
        try:
            await self._database.command("ping")
        except PyMongoError as error:
            raise _classify(error, "ping") from None

    async def insert(self, documents: Sequence[HistoryDocument]) -> tuple[DocumentFailure, ...]:
        # insert_many adds an `_id` to each document in place: a document retried after a failed
        # attempt keeps the `_id` of its first attempt, so a duplicate written by such a retry has
        # the same `_id` as the original (time-series collections do not enforce `_id` unique).
        try:
            await self._samples.insert_many(documents, ordered=False)
        except BulkWriteError as error:
            return _failures(error.details, len(documents))
        except (PyMongoError, BSONError) as error:  # BSONError: a document the client cannot encode
            raise _classify(error, "insert") from None
        return ()

    async def close(self) -> None:
        await self._client.close()

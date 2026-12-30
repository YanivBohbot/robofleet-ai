"""History store adapter (mongo_store.py) without a MongoDB: error classification over a fake
collection, and the worker's MongoDB settings. The real driver is covered by
test_telemetry_integration.py (Testcontainers)."""

import asyncio
from collections.abc import Iterable
from typing import Any

import pytest
from pydantic import ValidationError
from pymongo.errors import (
    AutoReconnect,
    BulkWriteError,
    DocumentTooLarge,
    NetworkTimeout,
    NotPrimaryError,
    OperationFailure,
    ServerSelectionTimeoutError,
)

from robofleet_telemetry_worker.config import WorkerSettings, describe_errors
from robofleet_telemetry_worker.external_systems import (
    DocumentFailure,
    StoreFatalError,
    StoreUnavailableError,
)
from robofleet_telemetry_worker.mongo_store import (
    PERMANENT_DOCUMENT_CODES,
    SAMPLES_COLLECTION,
    TELEMETRY_DATABASE,
    MongoHistoryStore,
    create_mongo_client,
)

SECRET_PAYLOAD = "rbt-secret-payload-value"


def _docs(count: int) -> list[dict[str, Any]]:
    return [{"sequence": n, "meta": {"robot_id": SECRET_PAYLOAD}} for n in range(count)]


class _FakeCollection:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple[list[dict[str, Any]], bool]] = []

    async def insert_many(self, documents: Iterable[dict[str, Any]], ordered: bool = True) -> Any:
        self.calls.append((list(documents), ordered))
        if self.error is not None:
            raise self.error
        return None


class _FakeDatabase:
    def __init__(self, collection: _FakeCollection, ping_error: Exception | None = None) -> None:
        self.collection = collection
        self.ping_error = ping_error
        self.names: list[str] = []
        self.commands: list[str] = []

    def get_collection(self, name: str) -> _FakeCollection:
        self.names.append(name)
        return self.collection

    async def command(self, name: str) -> dict[str, Any]:
        self.commands.append(name)
        if self.ping_error is not None:
            raise self.ping_error
        return {"ok": 1}


class _FakeClient:
    def __init__(self, database: _FakeDatabase) -> None:
        self.database = database
        self.databases: list[str] = []
        self.closed = False

    def get_database(self, name: str) -> _FakeDatabase:
        self.databases.append(name)
        return self.database

    async def close(self) -> None:
        self.closed = True


def _store(
    error: Exception | None = None, ping_error: Exception | None = None
) -> tuple[MongoHistoryStore, _FakeClient]:
    client = _FakeClient(_FakeDatabase(_FakeCollection(error), ping_error))
    return MongoHistoryStore(client), client


def _bulk_error(write_errors: list[dict[str, Any]], **extra: Any) -> BulkWriteError:
    details: dict[str, Any] = {
        "writeErrors": write_errors,
        "writeConcernErrors": [],
        "nInserted": 0,
        **extra,
    }
    return BulkWriteError(details)


def _write_error(index: int, code: int) -> dict[str, Any]:
    # As bulk_shared builds it: the failed operation (the whole document) rides along in `op`.
    return {"index": index, "code": code, "errmsg": f"failed {SECRET_PAYLOAD}", "op": {"x": 1}}


def test_store_inserts_the_batch_unordered_into_telemetry_samples() -> None:
    store, client = _store()
    documents = _docs(3)

    assert asyncio.run(store.insert(documents)) == ()

    assert client.databases == [TELEMETRY_DATABASE]
    assert client.database.names == [SAMPLES_COLLECTION]
    assert client.database.collection.calls == [(documents, False)]


def test_a_partial_bulk_failure_reports_each_failed_document_by_index() -> None:
    error = _bulk_error([_write_error(1, 91), _write_error(3, 121), _write_error(4, 11000)])
    store, _ = _store(error)

    failures = asyncio.run(store.insert(_docs(5)))

    # 91 ShutdownInProgress: retryable. 121 DocumentValidationFailure: rejected for good.
    # 11000 duplicate key: the document is already stored, so it is durable (not a failure).
    assert failures == (
        DocumentFailure(index=1, code=91, retryable=True),
        DocumentFailure(index=3, code=121, retryable=False),
    )


@pytest.mark.parametrize("code", sorted(PERMANENT_DOCUMENT_CODES))
def test_only_the_permanent_document_codes_reject_a_document_for_good(code: int) -> None:
    store, _ = _store(_bulk_error([_write_error(0, code)]))
    assert asyncio.run(store.insert(_docs(1))) == (
        DocumentFailure(index=0, code=code, retryable=False),
    )


def test_the_permanent_document_codes_are_the_verified_allowlist() -> None:
    # mongo/base/error_codes.yml (r8.0.4): BadValue, DocumentValidationFailure, BSONObjectTooLarge.
    assert frozenset({2, 121, 10334}) == PERMANENT_DOCUMENT_CODES


@pytest.mark.parametrize("code", [64, 402, 999_999, None])
def test_any_other_document_code_or_none_is_retryable(code: int | None) -> None:
    # Inverted classification: an unknown or transient code costs the bounded retry budget (then
    # exit 1), never a record wrongly dead-lettered.
    item: dict[str, Any] = {"index": 0, "errmsg": "failed", "op": {"robot": SECRET_PAYLOAD}}
    if code is not None:
        item["code"] = code
    store, _ = _store(_bulk_error([item]))
    assert asyncio.run(store.insert(_docs(1))) == (
        DocumentFailure(index=0, code=code, retryable=True),
    )


def test_a_not_primary_error_never_echoes_the_server_reply() -> None:
    error = NotPrimaryError(
        "not primary", {"code": 10107, "errmsg": "not primary", "op": {"robot": SECRET_PAYLOAD}}
    )
    assert SECRET_PAYLOAD in str(error)  # PyMongo appends the full reply: the trap is real
    store, _ = _store(error)
    with pytest.raises(StoreUnavailableError) as caught:
        asyncio.run(store.insert(_docs(1)))
    assert str(caught.value) == "MongoDB insert: NotPrimaryError (code 10107)"


def test_a_write_concern_error_retries_every_document_not_failed_otherwise() -> None:
    error = _bulk_error(
        [_write_error(0, 121)], writeConcernErrors=[{"code": 64, "errmsg": "waiting"}]
    )
    store, _ = _store(error)

    failures = asyncio.run(store.insert(_docs(3)))

    assert failures == (
        DocumentFailure(index=0, code=121, retryable=False),
        DocumentFailure(index=1, code=64, retryable=True),
        DocumentFailure(index=2, code=64, retryable=True),
    )


def test_a_write_error_with_an_index_outside_the_batch_makes_the_whole_call_retryable() -> None:
    store, _ = _store(_bulk_error([_write_error(7, 121)]))
    with pytest.raises(StoreUnavailableError):
        asyncio.run(store.insert(_docs(2)))


@pytest.mark.parametrize(
    "error",
    [
        AutoReconnect("connection closed"),
        NetworkTimeout("timed out"),
        NotPrimaryError("not primary"),
        ServerSelectionTimeoutError("No servers found yet"),
        OperationFailure("shutting down", code=91),
        OperationFailure("time limit", code=50),
    ],
)
def test_transient_mongo_errors_are_retryable(error: Exception) -> None:
    store, _ = _store(error)
    with pytest.raises(StoreUnavailableError):
        asyncio.run(store.insert(_docs(1)))


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (OperationFailure("Authentication failed.", code=18), "18"),
        (OperationFailure("not authorized", code=13), "13"),
        (OperationFailure("bad value", code=2), "2"),
        (DocumentTooLarge("too large"), "DocumentTooLarge"),
    ],
)
def test_a_whole_call_refusal_is_fatal_and_never_echoes_the_error_details(
    error: Exception, code: str
) -> None:
    store, _ = _store(error)
    with pytest.raises(StoreFatalError) as caught:
        asyncio.run(store.insert(_docs(1)))
    assert code in str(caught.value)


def test_error_messages_never_carry_the_documents() -> None:
    # str(OperationFailure) appends "full error: {details}", and a bulk error's details hold the
    # failed documents (`op`): the adapter must never pass that text on.
    failure = OperationFailure("bad", code=2, details={"op": {"robot": SECRET_PAYLOAD}})
    assert SECRET_PAYLOAD in str(failure)  # the trap is real
    store, _ = _store(failure)
    with pytest.raises(StoreFatalError) as caught:
        asyncio.run(store.insert(_docs(1)))
    assert SECRET_PAYLOAD not in str(caught.value)


def test_check_pings_with_the_writer_credentials_and_maps_errors() -> None:
    store, client = _store()
    asyncio.run(store.check())
    assert client.database.commands == ["ping"]

    store, _ = _store(ping_error=OperationFailure("Authentication failed.", code=18))
    with pytest.raises(StoreFatalError, match="18"):
        asyncio.run(store.check())

    store, _ = _store(ping_error=ServerSelectionTimeoutError("No servers"))
    with pytest.raises(StoreUnavailableError):
        asyncio.run(store.check())


def test_close_closes_the_client() -> None:
    store, client = _store()
    asyncio.run(store.close())
    assert client.closed


def test_the_client_logs_in_as_the_writer_with_short_timeouts_and_no_driver_retry() -> None:
    async def build() -> dict[str, Any]:
        client = create_mongo_client("mongodb://127.0.0.1:27017", "test-only-writer-password")
        try:
            return {
                "credentials": client.options.pool_options._credentials,
                "write_concern": client.options.write_concern.document,
                "retry_writes": client.options.retry_writes,
                "retry_reads": client.options.retry_reads,
                "server_selection_s": client.options.server_selection_timeout,
                "connect_s": client.options.pool_options.connect_timeout,
                "socket_s": client.options.pool_options.socket_timeout,
            }
        finally:
            await client.close()

    options = asyncio.run(build())
    credentials = options["credentials"]
    assert (credentials.username, credentials.source) == ("telemetry_writer", "telemetry")
    assert options["write_concern"] == {"j": True}
    assert options["retry_writes"] is False
    assert options["retry_reads"] is False
    assert options["server_selection_s"] == 5.0
    assert options["connect_s"] == 5.0
    assert options["socket_s"] == 5.0


# --- settings ----------------------------------------------------------------------------------

_MONGO_ENV = (
    "TELEMETRY_MONGO_URL",
    "TELEMETRY_MONGO_WRITER_PASSWORD",
    "TELEMETRY_BATCH_MAX_RECORDS",
    "TELEMETRY_BATCH_MAX_WAIT_MS",
    "TELEMETRY_MAX_RECORD_BYTES",
)


@pytest.fixture
def mongo_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in _MONGO_ENV:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_mongo_and_batch_settings_defaults(mongo_env: pytest.MonkeyPatch) -> None:
    settings = WorkerSettings()
    assert settings.telemetry_mongo_url == "mongodb://127.0.0.1:27017"
    assert settings.mongo_writer_password_value() is None
    assert settings.telemetry_batch_max_records == 500
    assert settings.telemetry_batch_max_wait_ms == 200
    assert settings.telemetry_max_record_bytes == 65_536
    assert settings.mongo_hosts() == ["127.0.0.1:27017"]


def test_only_the_mongo_hosts_are_logged(mongo_env: pytest.MonkeyPatch) -> None:
    mongo_env.setenv("TELEMETRY_MONGO_URL", "mongodb://10.0.0.1:27017,10.0.0.2:27018/?appname=x")
    assert WorkerSettings().mongo_hosts() == ["10.0.0.1:27017", "10.0.0.2:27018"]


def test_the_writer_password_is_secret(mongo_env: pytest.MonkeyPatch) -> None:
    mongo_env.setenv("TELEMETRY_MONGO_WRITER_PASSWORD", "test-only-secret")
    settings = WorkerSettings()
    assert settings.mongo_writer_password_value() == "test-only-secret"
    assert "test-only-secret" not in repr(settings)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("TELEMETRY_MONGO_URL", "mongodb://telemetry_writer:test-only-secret@127.0.0.1:27017"),
        ("TELEMETRY_MONGO_URL", "mongodb://test-only-secret@127.0.0.1:27017"),
        ("TELEMETRY_MONGO_URL", "mongodb://localhost:27017/?x=test-only-secret"),
        ("TELEMETRY_MONGO_URL", "mongodb+srv://cluster.example.net/?x=test-only-secret"),
        ("TELEMETRY_MONGO_URL", "redis://127.0.0.1:27017/?x=test-only-secret"),
        ("TELEMETRY_MONGO_URL", "mongodb://127.0.0.1:99999/?x=test-only-secret"),
        ("TELEMETRY_BATCH_MAX_RECORDS", "0"),
        ("TELEMETRY_BATCH_MAX_RECORDS", "10001"),
        ("TELEMETRY_BATCH_MAX_WAIT_MS", "5"),
        ("TELEMETRY_BATCH_MAX_WAIT_MS", "5001"),
        ("TELEMETRY_MONGO_URL", "mongodb://127.0.0.1:27017/?authSource=test-only-secret"),
        (
            "TELEMETRY_MONGO_URL",
            "mongodb://127.0.0.1:27017/?authMechanism=SCRAM-SHA-256&x=test-only-secret",
        ),
        (
            "TELEMETRY_MONGO_URL",
            "mongodb://127.0.0.1:27017/?tls=true&tlsCertificateKeyFilePassword=test-only-secret",
        ),
        ("TELEMETRY_MAX_RECORD_BYTES", "1023"),
        ("TELEMETRY_MAX_RECORD_BYTES", "1048577"),
    ],
)
def test_invalid_mongo_settings_name_the_variable_without_echoing_it(
    mongo_env: pytest.MonkeyPatch, name: str, value: str
) -> None:
    mongo_env.setenv(name, value)
    with pytest.raises(ValidationError) as caught:
        WorkerSettings()
    lines = describe_errors(caught.value)
    assert lines
    assert lines[0].startswith(f"{name}:")
    assert all("test-only-secret" not in line for line in lines)
    assert "test-only-secret" not in str(caught.value)


def test_main_exits_2_when_the_writer_password_is_missing(
    mongo_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from robofleet_telemetry_worker.__main__ import main

    assert main() == 2
    err = capsys.readouterr().err
    assert "robofleet-telemetry-worker: error: TELEMETRY_MONGO_WRITER_PASSWORD is not set" in err


def test_main_logs_only_the_class_of_an_unexpected_error_and_exits_1(
    mongo_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import io
    import json
    import logging

    from robofleet_telemetry_worker import __main__ as entry
    from robofleet_telemetry_worker.logs import configure_logging

    async def boom(*_args: object) -> int:
        raise RuntimeError(f"unexpected failure quoting {SECRET_PAYLOAD}")

    mongo_env.setenv("TELEMETRY_MONGO_WRITER_PASSWORD", "test-only-secret")
    mongo_env.setattr(entry, "run", boom)
    stream = io.StringIO()
    mongo_env.setattr(entry, "configure_logging", lambda: configure_logging(stream, logging.INFO))

    assert entry.main() == 1

    output = stream.getvalue() + capsys.readouterr().err
    assert SECRET_PAYLOAD not in output
    assert "test-only-secret" not in output
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert [(line["msg"], line["error_type"]) for line in lines] == [
        ("worker failed: unexpected error", "RuntimeError")
    ]

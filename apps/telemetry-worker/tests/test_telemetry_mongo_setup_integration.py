"""The telemetry history store's setup command against a real MongoDB (Testcontainers, Docker).

    uv run pytest -m integration -k telemetry

Image matches infrastructure/compose (`mongo:8.0.40`, `--noscripting`), published on 127.0.0.1
only. `apply_all` (the code of `robofleet-telemetry-worker-db`, Phase 2 step H1) runs against it;
then these tests prove:
- `telemetry.samples` is a time-series collection (`ingested_at`, `meta`, `seconds`) with the TTL,
  and has the `{ meta.robot_id: 1, occurred_at: -1 }` index;
- a second run changes nothing (collection options, indexes, the role's privileges, the user's
  roles), a new TTL is applied in place, and a new password replaces the old one;
- `telemetry_writer` (custom role `telemetry_samples_writer`: `insert` on `telemetry.samples` and
  nothing else) can `insert_many` into the time-series collection, and gets "unauthorized"
  (code 13) for every other action there (find, update, delete, drop, create_index,
  create_collection) and on any other database (`fleet_agent`, `admin`, another one);
- MEASURED limit: once `samples` is dropped, a writer insert re-creates it as a PLAIN collection
  (the `insert` action allows implicit creation); the next setup run refuses it (exit 1);
- a `samples` collection of another shape makes the command stop (exit 1), untouched.
"""

import socket
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from pymongo import MongoClient
from pymongo.errors import OperationFailure, PyMongoError
from testcontainers.core.container import DockerContainer

from robofleet_telemetry_worker import mongo_setup
from robofleet_telemetry_worker.mongo_setup import (
    DEFAULT_HISTORY_TTL_S,
    ROBOT_HISTORY_INDEX,
    SetupConflictError,
    apply_all,
)

pytestmark = pytest.mark.integration

MONGO_IMAGE = "mongo:8.0.40"  # keep in step with infrastructure/compose/compose.yaml
ROOT_PASSWORD = "test-only-mongo-root-password"
NEW_WRITER_PASSWORD = "test-only-telemetry-writer-password-2"
AUTH_FAILED = 18  # MongoDB error code of a failed login
WRITER_PASSWORD = "test-only-telemetry-writer-password"
UNAUTHORIZED = 13  # MongoDB error code of a refused action
Document = dict[str, Any]


@dataclass(frozen=True)
class Urls:
    admin: str
    writer: str
    port: int


def _writer_url(port: int, password: str, database: str = "telemetry") -> str:
    return (
        f"mongodb://telemetry_writer:{password}@127.0.0.1:{port}/{database}?authSource={database}"
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture(scope="module")
def urls() -> Iterator[Urls]:
    port = _free_port()
    container = (
        DockerContainer(MONGO_IMAGE)
        .with_envs(MONGO_INITDB_ROOT_USERNAME="robofleet", MONGO_INITDB_ROOT_PASSWORD=ROOT_PASSWORD)
        .with_command("--noscripting")
    )
    cast(dict[str, Any], container.ports)["27017/tcp"] = ("127.0.0.1", port)
    admin = f"mongodb://robofleet:{ROOT_PASSWORD}@127.0.0.1:{port}/?authSource=admin"
    with container:
        deadline = time.monotonic() + 90
        while True:
            try:
                with MongoClient[Document](admin, serverSelectionTimeoutMS=2_000) as client:
                    client.admin.command("ping")
                    client.admin.command("usersInfo", "robofleet")  # the root user exists
                break
            except PyMongoError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(1)
        apply_all(admin, WRITER_PASSWORD, DEFAULT_HISTORY_TTL_S)
        # Another owner's database, as the fleet agent's setup would leave it.
        with MongoClient[Document](admin) as client:
            client.fleet_agent.incident_notes.insert_one({"robot_id": "rbt-sim-amr-0001"})
        yield Urls(admin=admin, writer=_writer_url(port, WRITER_PASSWORD), port=port)


def _samples_info(client: MongoClient[Document]) -> Document:
    found = list(client.telemetry.list_collections(filter={"name": "samples"}))
    assert len(found) == 1
    return dict(found[0])


def _state(admin: str) -> tuple[Document, Document, list[list[Document]], list[list[Document]]]:
    """The collection options, its indexes, the role's privileges and the writer's roles."""
    with MongoClient[Document](admin) as client:
        options: Document = _samples_info(client)["options"]
        indexes = dict(client.telemetry.samples.index_information())
        found = client.telemetry.command(
            "rolesInfo", "telemetry_samples_writer", showPrivileges=True
        )["roles"]
        privileges: list[list[Document]] = [role["privileges"] for role in found]
        users = client.telemetry.command("usersInfo", "telemetry_writer")["users"]
        roles: list[list[Document]] = [user["roles"] for user in users]
    return options, indexes, privileges, roles


def _sample(robot: str = "rbt-sim-amr-0001") -> Document:
    return {
        "ingested_at": datetime.now(UTC),
        "occurred_at": datetime(2026, 1, 1, 8, 0, tzinfo=UTC),  # the simulator's past clock
        "event_id": "00000000-0000-4000-8000-000000000001",
        "event_type": "robot.telemetry.v1",
        "meta": {"robot_id": robot, "site_id": "site-1", "schema_version": 1},
        "battery_soc": 0.8,
    }


def test_samples_is_a_time_series_collection_with_the_ttl(urls: Urls) -> None:
    with MongoClient[Document](urls.admin) as client:
        info = _samples_info(client)
    assert info["type"] == "timeseries"
    timeseries = info["options"]["timeseries"]
    assert timeseries["timeField"] == "ingested_at"
    assert timeseries["metaField"] == "meta"
    assert timeseries["granularity"] == "seconds"
    assert info["options"]["expireAfterSeconds"] == 2_592_000


def test_samples_has_the_robot_history_index(urls: Urls) -> None:
    with MongoClient[Document](urls.admin) as client:
        indexes = client.telemetry.samples.index_information()
    assert indexes[ROBOT_HISTORY_INDEX]["key"] == [("meta.robot_id", 1), ("occurred_at", -1)]
    assert not indexes[ROBOT_HISTORY_INDEX].get("unique", False)


def test_a_second_run_changes_nothing(urls: Urls) -> None:
    before = _state(urls.admin)
    applied = apply_all(urls.admin, WRITER_PASSWORD, DEFAULT_HISTORY_TTL_S)
    assert applied[0] == "collection samples (unchanged, ttl 2592000 s)"
    assert _state(urls.admin) == before
    assert before[2] == [
        [{"resource": {"db": "telemetry", "collection": "samples"}, "actions": ["insert"]}]
    ]
    assert before[3] == [[{"role": "telemetry_samples_writer", "db": "telemetry"}]]


def test_a_new_password_replaces_the_old_one(urls: Urls) -> None:
    try:
        apply_all(urls.admin, NEW_WRITER_PASSWORD, DEFAULT_HISTORY_TTL_S)
        with MongoClient[Document](urls.writer) as old, pytest.raises(OperationFailure) as caught:
            old.telemetry.samples.insert_one(_sample())
        assert caught.value.code == AUTH_FAILED
        with MongoClient[Document](_writer_url(urls.port, NEW_WRITER_PASSWORD)) as new:
            new.telemetry.samples.insert_one(_sample())
    finally:
        apply_all(urls.admin, WRITER_PASSWORD, DEFAULT_HISTORY_TTL_S)


def test_a_new_ttl_is_applied_in_place(urls: Urls) -> None:
    try:
        applied = apply_all(urls.admin, WRITER_PASSWORD, 3600)
        assert applied[0] == "collection samples (ttl updated, ttl 3600 s)"
        assert _state(urls.admin)[0]["expireAfterSeconds"] == 3600
    finally:
        apply_all(urls.admin, WRITER_PASSWORD, DEFAULT_HISTORY_TTL_S)


def test_the_writer_can_insert_many_into_the_time_series_collection(urls: Urls) -> None:
    documents = [_sample(f"rbt-sim-amr-000{n}") for n in range(1, 4)]
    with MongoClient[Document](urls.writer) as client:
        result = client.telemetry.samples.insert_many(documents, ordered=False)
    assert len(result.inserted_ids) == 3
    with MongoClient[Document](urls.admin) as client:
        robots = {"rbt-sim-amr-0001", "rbt-sim-amr-0002", "rbt-sim-amr-0003"}
        query = {"meta.robot_id": {"$in": sorted(robots)}}
        assert client.telemetry.samples.count_documents(query) >= 3


FORBIDDEN_ON_SAMPLES: dict[str, Any] = {
    "find": lambda c: c.telemetry.samples.find_one({}),
    "update_one": lambda c: c.telemetry.samples.update_one({}, {"$set": {"battery_soc": 0}}),
    "delete_many": lambda c: c.telemetry.samples.delete_many({}),
    "drop": lambda c: c.telemetry.samples.drop(),
    "create_index": lambda c: c.telemetry.samples.create_index("event_id"),
    "create_collection": lambda c: c.telemetry.create_collection("x"),
    "insert_other_collection": lambda c: c.telemetry.other.insert_one({"x": 1}),
}


@pytest.mark.parametrize("action", sorted(FORBIDDEN_ON_SAMPLES))
def test_the_writer_can_do_nothing_else_in_telemetry(urls: Urls, action: str) -> None:
    with MongoClient[Document](urls.writer) as client, pytest.raises(OperationFailure) as caught:
        FORBIDDEN_ON_SAMPLES[action](client)
    assert caught.value.code == UNAUTHORIZED
    with MongoClient[Document](urls.admin) as client:
        assert _samples_info(client)["type"] == "timeseries"  # still there, still time-series


def test_a_writer_insert_after_a_drop_recreates_a_plain_collection_that_setup_refuses(
    urls: Urls, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """MEASURED on mongo:8.0.40, not wanted: the `insert` action alone lets an insert create a
    missing collection implicitly, as a PLAIN collection (no privilege can forbid that). The setup
    command orders collection -> role -> user so this cannot happen on a fresh store, and its next
    run refuses the plain collection (exit 1) instead of building on it."""
    # A separate database (same code, other name), so the shared `telemetry` one is untouched.
    monkeypatch.setattr(mongo_setup, "TELEMETRY_DATABASE", "telemetry_dropped")
    apply_all(urls.admin, WRITER_PASSWORD, DEFAULT_HISTORY_TTL_S)
    with MongoClient[Document](urls.admin) as admin:
        admin.telemetry_dropped.samples.drop()
        writer_url = _writer_url(urls.port, WRITER_PASSWORD, "telemetry_dropped")
        with MongoClient[Document](writer_url) as writer:
            writer.telemetry_dropped.samples.insert_one(_sample())
        info = next(admin.telemetry_dropped.list_collections(filter={"name": "samples"}))
        assert info["type"] == "collection"  # plain, not time-series: no TTL
    monkeypatch.setenv("TELEMETRY_MONGO_ADMIN_URL", urls.admin)
    monkeypatch.setenv("TELEMETRY_MONGO_WRITER_PASSWORD", WRITER_PASSWORD)
    assert mongo_setup.main([]) == 1
    assert "not a time-series collection" in capsys.readouterr().err


@pytest.mark.parametrize("database", ["fleet_agent", "admin", "other"])
def test_the_writer_cannot_read_another_database(urls: Urls, database: str) -> None:
    with MongoClient[Document](urls.writer) as client, pytest.raises(OperationFailure) as caught:
        client[database].incident_notes.find_one({})
    assert caught.value.code == UNAUTHORIZED


@pytest.mark.parametrize("database", ["fleet_agent", "other"])
def test_the_writer_cannot_write_another_database(urls: Urls, database: str) -> None:
    with MongoClient[Document](urls.writer) as client, pytest.raises(OperationFailure) as caught:
        client[database].samples.insert_one({"x": 1})
    assert caught.value.code == UNAUTHORIZED


def test_a_collection_of_another_shape_stops_the_command(
    urls: Urls, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A separate database, so the shared `telemetry` one is untouched: same code, other name.
    monkeypatch.setattr(mongo_setup, "TELEMETRY_DATABASE", "telemetry_conflict")
    with MongoClient[Document](urls.admin) as client:
        client.telemetry_conflict.create_collection("samples")  # a plain collection
        with pytest.raises(SetupConflictError, match="not a time-series collection"):
            apply_all(urls.admin, WRITER_PASSWORD, DEFAULT_HISTORY_TTL_S)
        monkeypatch.setenv("TELEMETRY_MONGO_ADMIN_URL", urls.admin)
        monkeypatch.setenv("TELEMETRY_MONGO_WRITER_PASSWORD", WRITER_PASSWORD)
        assert mongo_setup.main([]) == 1
        assert "not a time-series collection" in capsys.readouterr().err
        info = next(client.telemetry_conflict.list_collections(filter={"name": "samples"}))
        assert info["type"] == "collection"  # left as it was

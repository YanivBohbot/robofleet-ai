"""The maintenance store and the reader role against a real PostgreSQL (Testcontainers, Docker).

    uv run pytest -m integration -k fleet_agent

Image matches infrastructure/compose (`postgres:18.7-alpine`), published on 127.0.0.1 only.
Applies the package's migration, fictional seed and reader role with the same code as
`robofleet-fleet-agent-db` (as the owner), creates stand-ins for the backend's `identity` and
`fleet` schemas, then proves what the runtime role `fleet_agent_reader` can and cannot do, and
that the store refuses to query when it is connected as anyone else (the owner, a superuser).
"""

import asyncio
import socket
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, cast

import psycopg
import pytest
from psycopg import sql
from testcontainers.core.container import DockerContainer

from robofleet_fleet_agent.db.apply import apply_files, sql_files
from robofleet_fleet_agent.tools.sql.maintenance_store import (
    ROLE_QUERY,
    MaintenanceStoreUnavailableError,
    PostgresMaintenanceStore,
)

pytestmark = pytest.mark.integration

POSTGRES_IMAGE = "postgres:18.7-alpine"  # keep in step with infrastructure/compose/compose.yaml
PASSWORD = "test-only-postgres-password"
READER_PASSWORD = "test-only-reader-password"


@dataclass(frozen=True)
class Urls:
    admin: str
    reader: str
    port: int


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _reader_url(port: int, password: str = READER_PASSWORD) -> str:
    return f"postgresql://fleet_agent_reader:{password}@127.0.0.1:{port}/robofleet"


@pytest.fixture(scope="module")
def urls() -> Iterator[Urls]:
    port = _free_port()
    container = DockerContainer(POSTGRES_IMAGE).with_envs(
        POSTGRES_USER="robofleet", POSTGRES_PASSWORD=PASSWORD, POSTGRES_DB="robofleet"
    )
    # with_bind_ports() would bind 0.0.0.0; docker-py accepts a (host_ip, host_port) tuple.
    cast(dict[str, Any], container.ports)["5432/tcp"] = ("127.0.0.1", port)
    admin = f"postgresql://robofleet:{PASSWORD}@127.0.0.1:{port}/robofleet"
    with container:
        deadline = time.monotonic() + 60
        while True:
            try:
                with psycopg.connect(admin, connect_timeout=2) as connection:
                    connection.execute("SELECT 1")
                break
            except psycopg.OperationalError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
        # Stand-ins for the backend's schemas, owned by the same superuser as in compose.
        with psycopg.connect(admin) as connection:
            connection.execute(
                "CREATE SCHEMA identity; CREATE TABLE identity.users (id int, password_hash text);"
                "INSERT INTO identity.users VALUES (1, 'x');"
                "CREATE SCHEMA fleet; CREATE TABLE fleet.robots (id text);"
                "INSERT INTO fleet.robots VALUES ('rbt-sim-amr-0001');"
            )
        apply_files(
            admin, sql_files("migrations") + sql_files("seed"), reader_password=READER_PASSWORD
        )
        yield Urls(admin=admin, reader=_reader_url(port), port=port)


def test_the_migration_seed_and_role_are_idempotent(urls: Urls) -> None:
    applied = apply_files(
        urls.admin, sql_files("migrations") + sql_files("seed"), reader_password=READER_PASSWORD
    )
    assert applied[-1] == "role fleet_agent_reader"
    with psycopg.connect(urls.admin) as connection:
        row = connection.execute(
            "SELECT count(*), bool_and(demo_data) FROM fleet_agent.maintenance_event"
        ).fetchone()
    assert row == (9, True)


def test_the_reader_role_has_no_special_attributes(urls: Urls) -> None:
    with psycopg.connect(urls.admin) as connection:
        row = connection.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, rolcanlogin"
            " FROM pg_roles WHERE rolname = 'fleet_agent_reader'"
        ).fetchone()
        grants = connection.execute(
            "SELECT table_schema, table_name, privilege_type"
            " FROM information_schema.role_table_grants WHERE grantee = 'fleet_agent_reader'"
        ).fetchall()
    assert row == (False, False, False, False, False, True)
    assert grants == [("fleet_agent", "maintenance_event", "SELECT")]


def test_the_store_returns_newest_first_and_respects_the_limit(urls: Urls) -> None:
    store = PostgresMaintenanceStore(urls.reader)
    events = asyncio.run(store.recent_events("rbt-sim-amr-0002", 2))
    assert [event.kind for event in events] == ["inspection", "calibration"]
    assert all(event.robot_id == "rbt-sim-amr-0002" for event in events)
    assert all(event.demo_data for event in events)
    assert events[0].occurred_at.tzinfo is not None


def test_an_unknown_robot_has_no_history(urls: Urls) -> None:
    store = PostgresMaintenanceStore(urls.reader)
    assert asyncio.run(store.recent_events("rbt-sim-amr-0099", 10)) == []


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO fleet_agent.maintenance_event (robot_id, occurred_at, kind, summary,"
        " performed_by) VALUES ('rbt-sim-amr-0001', now(), 'inspection', 'x', 'y')",
        "UPDATE fleet_agent.maintenance_event SET summary = 'tampered'",
        "DELETE FROM fleet_agent.maintenance_event",
        "TRUNCATE fleet_agent.maintenance_event",
        "CREATE TABLE fleet_agent.planted (id int)",
        "CREATE TABLE public.planted (id int)",
    ],
)
def test_the_reader_cannot_write_even_with_read_only_turned_off(urls: Urls, statement: str) -> None:
    # The role default `default_transaction_read_only=on` is only a default: the reader may turn
    # it off. The privileges are what stop the write.
    with psycopg.connect(urls.reader, autocommit=True) as connection:
        connection.execute("SET default_transaction_read_only = off")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute(statement)


def test_the_reader_session_is_read_only_by_default(urls: Urls) -> None:
    with psycopg.connect(urls.reader) as connection:
        value = connection.execute("SHOW default_transaction_read_only").fetchone()
    assert value == ("on",)


@pytest.mark.parametrize(("schema", "table"), [("identity", "users"), ("fleet", "robots")])
def test_the_reader_cannot_read_the_backend_schemas(urls: Urls, schema: str, table: str) -> None:
    query = sql.SQL("SELECT * FROM {}").format(sql.Identifier(schema, table))
    with (
        pytest.raises(psycopg.errors.InsufficientPrivilege),
        psycopg.connect(urls.reader) as connection,
    ):
        connection.execute(query)


def test_re_running_with_a_new_password_rotates_it(urls: Urls) -> None:
    new_password = "test-only-rotated-password"
    files = sql_files("migrations")
    try:
        apply_files(urls.admin, files, reader_password=new_password)
        with psycopg.connect(_reader_url(urls.port, new_password)) as connection:
            connection.execute("SELECT 1")
        with pytest.raises(psycopg.OperationalError):
            psycopg.connect(urls.reader, connect_timeout=3).close()
    finally:
        apply_files(urls.admin, files, reader_password=READER_PASSWORD)


def test_the_table_rejects_bad_rows(urls: Urls) -> None:
    with (
        pytest.raises(psycopg.errors.CheckViolation),
        psycopg.connect(urls.admin) as connection,
    ):
        connection.execute(
            "INSERT INTO fleet_agent.maintenance_event "
            "(robot_id, occurred_at, kind, summary, performed_by) "
            "VALUES ('NOT A ROBOT', now(), 'inspection', 'x', 'y')"
        )


def test_an_unreachable_database_raises_without_the_url() -> None:
    url = _reader_url(_free_port())
    store = PostgresMaintenanceStore(url)
    with pytest.raises(MaintenanceStoreUnavailableError) as raised:
        asyncio.run(store.recent_events("rbt-sim-amr-0002", 5))
    assert READER_PASSWORD not in str(raised.value)
    assert "127.0.0.1" not in str(raised.value)


def test_the_store_refuses_to_query_as_the_owner(urls: Urls) -> None:
    # Defence in depth: even if an owner URL slipped past the settings, the store checks
    # `current_user` and `rolsuper` on the live connection and reads nothing. The compose owner
    # (POSTGRES_USER) is a superuser.
    store = PostgresMaintenanceStore(urls.admin)
    with pytest.raises(MaintenanceStoreUnavailableError) as raised:
        asyncio.run(store.recent_events("rbt-sim-amr-0002", 5))
    assert str(raised.value) == "UnexpectedDatabaseRoleError"
    assert PASSWORD not in str(raised.value)


def test_the_role_query_sees_the_reader_as_a_non_superuser(urls: Urls) -> None:
    with psycopg.connect(urls.reader) as connection:
        row = connection.execute(ROLE_QUERY).fetchone()
    assert row == ("fleet_agent_reader", False)

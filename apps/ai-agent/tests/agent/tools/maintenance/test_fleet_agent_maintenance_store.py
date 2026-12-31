"""The PostgreSQL adapter without a database: the error mapping (nothing raw reaches Strands) and
the defence-in-depth role check (it queries nothing unless it is `fleet_agent_reader`)."""

import asyncio
from typing import Any

import pytest

from robofleet_fleet_agent.agent.tools.data_sources import MaintenanceStoreUnavailableError
from robofleet_fleet_agent.agent.tools.maintenance.maintenance_store import (
    HISTORY_QUERY,
    ROLE_QUERY,
    PostgresMaintenanceStore,
)

URL = "postgresql://fleet_agent_reader:test-only-pw@127.0.0.1:5432/robofleet"


def test_an_unexpected_error_becomes_unavailable_with_the_class_name_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_connect(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError(f"internal detail {URL}")

    monkeypatch.setattr("psycopg.connect", broken_connect)
    with pytest.raises(MaintenanceStoreUnavailableError) as raised:
        asyncio.run(PostgresMaintenanceStore(URL).recent_events("rbt-sim-amr-0002", 5))
    assert str(raised.value) == "RuntimeError"
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__


def test_the_query_selects_the_demo_data_column() -> None:
    assert "demo_data" in HISTORY_QUERY


class _FakeCursor:
    """Answers the role query with `role_row`, and records every statement."""

    def __init__(self, role_row: tuple[Any, ...] | None) -> None:
        self.role_row = role_row
        self.statements: list[str] = []

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def execute(self, query: str, _params: object = None) -> None:
        self.statements.append(query)

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.role_row

    def fetchall(self) -> list[tuple[Any, ...]]:
        return []


class _FakeConnection:
    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor

    def __enter__(self) -> "_FakeConnection":
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def cursor(self) -> _FakeCursor:
        return self._cursor


@pytest.mark.parametrize(
    "role_row",
    [
        ("robofleet", True),  # the compose owner, a superuser
        ("robofleet", False),  # another role
        ("fleet_agent_reader", True),  # the right name, but a superuser
        None,  # no pg_roles row
    ],
)
def test_the_store_refuses_to_query_as_another_role(
    monkeypatch: pytest.MonkeyPatch, role_row: tuple[Any, ...] | None
) -> None:
    cursor = _FakeCursor(role_row)
    monkeypatch.setattr("psycopg.connect", lambda *_args, **_kwargs: _FakeConnection(cursor))
    with pytest.raises(MaintenanceStoreUnavailableError) as raised:
        asyncio.run(PostgresMaintenanceStore(URL).recent_events("rbt-sim-amr-0002", 5))
    assert str(raised.value) == "UnexpectedDatabaseRoleError"
    assert cursor.statements == [ROLE_QUERY]  # the history query never ran


def test_the_store_queries_once_the_role_is_the_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    cursor = _FakeCursor(("fleet_agent_reader", False))
    monkeypatch.setattr("psycopg.connect", lambda *_args, **_kwargs: _FakeConnection(cursor))
    assert asyncio.run(PostgresMaintenanceStore(URL).recent_events("rbt-sim-amr-0002", 5)) == []
    assert cursor.statements == [ROLE_QUERY, HISTORY_QUERY]


def test_a_refusal_is_logged_with_the_class_name_only(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cursor = _FakeCursor(("robofleet", True))
    monkeypatch.setattr("psycopg.connect", lambda *_args, **_kwargs: _FakeConnection(cursor))
    with caplog.at_level("WARNING"), pytest.raises(MaintenanceStoreUnavailableError):
        asyncio.run(PostgresMaintenanceStore(URL).recent_events("rbt-sim-amr-0002", 5))
    record = next(r for r in caplog.records if r.getMessage() == "maintenance store unavailable")
    assert record.__dict__["fields"] == {"error_class": "UnexpectedDatabaseRoleError"}
    assert "test-only-pw" not in caplog.text

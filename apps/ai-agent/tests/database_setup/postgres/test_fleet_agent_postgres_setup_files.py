"""The migration and demo seed files, and the apply command's refusals (no database)."""

import os

import pytest

from robofleet_fleet_agent.database_setup.postgres.setup_postgres import main, sql_files


def test_the_files_are_found_in_order() -> None:
    assert [f.name for f in sql_files("migrations")] == [
        "0001_maintenance_event.sql",
        "0002_maintenance_work_order.sql",
    ]
    assert [f.name for f in sql_files("seed")] == ["demo_maintenance_events.sql"]


def test_the_migrations_only_touch_their_own_schema() -> None:
    first, second = (f.read_text(encoding="utf-8").lower() for f in sql_files("migrations"))
    assert "create schema if not exists fleet_agent" in first
    assert "create table if not exists fleet_agent.maintenance_work_order" in second
    for sql in (first, second):
        assert "drop " not in sql
        assert "public." not in sql


def test_every_seed_row_is_fictional_demo_data() -> None:
    sql = sql_files("seed")[0].read_text(encoding="utf-8")
    assert sql.count("('rbt-sim-amr-000") == 9
    assert sql.count("'Fictional demo record: ") == 9
    assert sql.count("', true)") == 9
    assert "ON CONFLICT (robot_id, occurred_at, kind) DO NOTHING" in sql


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith("FLEET_AGENT_"):
            monkeypatch.delenv(name)


def test_main_never_falls_back_to_the_runtime_url(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The runtime URL is set, the admin URL is not: the command must refuse, not migrate with it.
    monkeypatch.setenv(
        "FLEET_AGENT_DATABASE_URL", "postgresql://fleet_agent_reader:reader-pw@127.0.0.1/db"
    )
    monkeypatch.setenv("FLEET_AGENT_DB_READER_PASSWORD", "reader-password-123")
    assert main([]) == 2
    err = capsys.readouterr().err
    assert "FLEET_AGENT_DB_ADMIN_URL is not set" in err
    assert "reader-pw" not in err


def test_main_refuses_without_a_reader_password(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FLEET_AGENT_DB_ADMIN_URL", "postgresql://robofleet:owner-pw@127.0.0.1/db")
    assert main([]) == 2
    err = capsys.readouterr().err
    assert "FLEET_AGENT_DB_READER_PASSWORD is not set" in err
    assert "owner-pw" not in err


def test_main_names_a_bad_url_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FLEET_AGENT_DB_ADMIN_URL", "mysql://u:secret-pw@127.0.0.1/db")
    monkeypatch.setenv("FLEET_AGENT_DB_READER_PASSWORD", "reader-password-123")
    assert main([]) == 2
    err = capsys.readouterr().err
    assert "FLEET_AGENT_DB_ADMIN_URL" in err
    assert "secret-pw" not in err


def test_main_refuses_a_short_reader_password_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FLEET_AGENT_DB_ADMIN_URL", "postgresql://robofleet:owner-pw@127.0.0.1/db")
    monkeypatch.setenv("FLEET_AGENT_DB_READER_PASSWORD", "tiny-pw")
    assert main([]) == 2
    err = capsys.readouterr().err
    assert "FLEET_AGENT_DB_READER_PASSWORD" in err
    assert "tiny-pw" not in err

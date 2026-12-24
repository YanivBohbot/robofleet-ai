"""Read-only adapter of the agent's own PostgreSQL table `fleet_agent.maintenance_event`.

The data source behind `get_maintenance_history`. The agent is the single writer of the
`fleet_agent` schema (CLAUDE.md constraint 4); this module never touches the backend's schemas.

- ONE fixed, parameterized query (`HISTORY_QUERY`); the model never writes SQL.
- It logs in as `fleet_agent_reader`, which may only SELECT the agent's own two tables
  (`postgres_setup/reader_role.py`); the session is read-only, with a 2 s statement timeout and a
  3 s connect timeout. Each connection checks `current_user` and `rolsuper` first.
- Any failure becomes `MaintenanceStoreUnavailableError` with the error class only.
- Sync psycopg in `asyncio.to_thread`: why, and the rest of the recipe, ARCHITECTURE.md 4.9.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import psycopg

from ...config.json_logs import get_logger
from ...config.store_roles import READER_ROLE

HISTORY_QUERY = (
    "SELECT robot_id, occurred_at, kind, summary, performed_by, demo_data "
    "FROM fleet_agent.maintenance_event "
    "WHERE robot_id = %(robot_id)s "
    "ORDER BY occurred_at DESC, id DESC "
    "LIMIT %(limit)s"
)
ROLE_QUERY = (
    "SELECT current_user, r.rolsuper FROM pg_catalog.pg_roles AS r WHERE r.rolname = current_user"
)
CONNECT_TIMEOUT_S = 3
STATEMENT_TIMEOUT_MS = 2000


@dataclass(frozen=True)
class MaintenanceEvent:
    robot_id: str
    occurred_at: datetime
    kind: str
    summary: str
    performed_by: str
    demo_data: bool  # True for the fictional seed rows


class MaintenanceStoreUnavailableError(Exception):
    """The database could not be reached or the query failed. Carries the error class only."""


class UnexpectedDatabaseRoleError(Exception):
    """The connection is not `fleet_agent_reader`, or is a superuser: nothing is queried."""


_log = get_logger("maintenance_store")


class MaintenanceStore(Protocol):
    """What the tool needs. Tests pass a fake; production passes `PostgresMaintenanceStore`."""

    async def recent_events(self, robot_id: str, limit: int) -> list[MaintenanceEvent]: ...


class PostgresMaintenanceStore:
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url  # holds a password: never logged, never in errors

    async def recent_events(self, robot_id: str, limit: int) -> list[MaintenanceEvent]:
        return await asyncio.to_thread(self._query, robot_id, limit)

    def _query(self, robot_id: str, limit: int) -> list[MaintenanceEvent]:
        options = f"-c statement_timeout={STATEMENT_TIMEOUT_MS} -c default_transaction_read_only=on"
        try:
            with (
                psycopg.connect(
                    self._database_url, connect_timeout=CONNECT_TIMEOUT_S, options=options
                ) as connection,
                connection.cursor() as cursor,
            ):
                cursor.execute(ROLE_QUERY)
                if cursor.fetchone() != (READER_ROLE, False):
                    raise UnexpectedDatabaseRoleError
                cursor.execute(HISTORY_QUERY, {"robot_id": robot_id, "limit": limit})
                rows = cursor.fetchall()
            return [
                MaintenanceEvent(
                    robot_id=row[0],
                    occurred_at=row[1],
                    kind=row[2],
                    summary=row[3],
                    performed_by=row[4],
                    demo_data=bool(row[5]),
                )
                for row in rows
            ]
        except Exception as error:
            # psycopg.Error and anything unexpected: the message can name the host or echo SQL,
            # so keep the class name only.
            _log.warning(
                "maintenance store unavailable",
                extra={"fields": {"error_class": type(error).__name__}},
            )
            raise MaintenanceStoreUnavailableError(type(error).__name__) from None

"""Read-only adapter of the agent's own PostgreSQL table `fleet_agent.maintenance_event`.

Role in the architecture: the data source behind the `get_maintenance_history` tool. The agent is
the single writer of the `fleet_agent` schema (CLAUDE.md constraint 4): only its migration and
seed script (`db/apply.py`) write it. This module never touches the backend's schemas (`identity`,
`fleet`): no shared tables, integration only through REST and Kafka (ADR-0003, ADR-0007).

Safety of the query:
- ONE fixed, parameterized query (`HISTORY_QUERY`). The model never writes SQL; it only picks a
  robot id (validated before this call) and a bounded `limit`.
- It connects as the role `fleet_agent_reader` (`FLEET_AGENT_DATABASE_URL`, enforced by the
  settings), which may only SELECT this one table (`db/reader_role.py`): the privileges are the
  boundary. The session is also read-only (`default_transaction_read_only=on`), with a 2 s
  statement timeout and a 3 s connect timeout.
- Defence in depth: before the query, each connection asks `SELECT current_user, rolsuper` and
  refuses to go on unless it is `fleet_agent_reader` and not a superuser
  (`UnexpectedDatabaseRoleError`). The settings already refuse any other user, but this check
  holds even if a URL slips past them. Connections are short-lived (one per call), so it runs
  once per call; a future connection pool would move it to the pool's `configure` hook.
- Any failure, expected or not, becomes `MaintenanceStoreUnavailableError` carrying the error
  class only, so no raw exception text (host, SQL) can reach Strands and the model. The class
  name, and nothing else, is also logged.

Why sync psycopg in a thread, not the async API: psycopg's async mode cannot run on Windows'
default Proactor event loop, which uvicorn uses here. A short-lived connection per call, run with
`asyncio.to_thread`, works on every loop and keeps the code simple. The volume is tiny (a few
calls per chat request at most). A connection pool would need the extra `psycopg-pool` package.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import psycopg

from ...config.json_logs import get_logger
from ...config.settings import READER_ROLE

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

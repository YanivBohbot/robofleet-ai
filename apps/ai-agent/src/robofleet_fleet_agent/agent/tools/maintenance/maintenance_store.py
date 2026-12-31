"""Reads the maintenance history in the agent's own PostgreSQL table.

- ONE fixed query with parameters: the model never writes SQL.
- It logs in as `fleet_agent_reader`, which may only read (`database_setup/postgres/`), and each
  connection asks the database who it is before the query.
- Any failure becomes `MaintenanceStoreUnavailableError`, with the class of the error only.
- psycopg runs in a thread (`asyncio.to_thread`): its async mode does not work with the event loop
  uvicorn uses on Windows.
"""

import asyncio

import psycopg

from ....config.json_logs import get_logger
from ....config.store_roles import READER_ROLE
from ..data_sources import MaintenanceEvent, MaintenanceStoreUnavailableError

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


class UnexpectedDatabaseRoleError(Exception):
    """The connection is not `fleet_agent_reader`, or is a superuser: nothing is queried."""


_log = get_logger("maintenance_store")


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

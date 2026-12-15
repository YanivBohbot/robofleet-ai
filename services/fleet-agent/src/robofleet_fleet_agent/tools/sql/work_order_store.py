"""INSERT-only adapter of `fleet_agent.maintenance_work_order`: the agent's only write (ADR-0020).

Role in the architecture: the data sink behind `propose_maintenance`, called ONLY after a human
approved the proposal through the API (the tool reaches this code on the resume of a Strands
interrupt, never on a model decision). It writes the agent's OWN schema (single writer per store,
CLAUDE.md constraint 4) and nothing else.

Same safety recipe as `maintenance_store.py` (the reader), read side by side:
- ONE fixed, parameterized statement (`INSERT_QUERY`); the model never writes SQL.
- It connects as `fleet_agent_work_order_writer` (`FLEET_AGENT_WORK_ORDER_DATABASE_URL`, enforced
  by the settings), which may only INSERT into this table (`db/writer_role.py`). No `RETURNING`:
  it would need SELECT, which the role does not have.
- `ON CONFLICT DO NOTHING` makes a replayed approval a no-op (the table's UNIQUE key is the
  proposer and the model's tool-use id), so a retry never creates a second work order.
- Before the insert, each connection checks `current_user` and refuses to go on unless it is the
  writer and not a superuser.
- Any failure becomes `WorkOrderStoreUnavailableError` with the error class only (no host, no SQL).
Sync psycopg in a thread, for the reason given in `maintenance_store.py` (Windows' Proactor loop).
"""

import asyncio
from dataclasses import dataclass
from typing import Protocol

import psycopg

from ...config.json_logs import get_logger
from ...config.settings import WRITER_ROLE
from .maintenance_store import CONNECT_TIMEOUT_S, ROLE_QUERY, STATEMENT_TIMEOUT_MS

INSERT_QUERY = (
    "INSERT INTO fleet_agent.maintenance_work_order "
    "(robot_id, summary, priority, proposed_by_sub_hash, approved_by_sub_hash, tool_use_id) "
    "VALUES (%(robot_id)s, %(summary)s, %(priority)s, %(proposed_by)s, %(approved_by)s, "
    "%(tool_use_id)s) "
    "ON CONFLICT DO NOTHING"
)


@dataclass(frozen=True)
class WorkOrder:
    robot_id: str
    summary: str
    priority: str  # low, medium or high
    proposed_by_sub_hash: str
    approved_by_sub_hash: str
    tool_use_id: str


class WorkOrderStoreUnavailableError(Exception):
    """The insert failed or could not be tried. Carries the error class only."""


class UnexpectedWriterRoleError(Exception):
    """The connection is not `fleet_agent_work_order_writer`, or is a superuser: nothing written."""


_log = get_logger("work_order_store")


class WorkOrderStore(Protocol):
    """What the tool needs. Tests pass a fake; production passes `PostgresWorkOrderStore`."""

    async def insert(self, order: WorkOrder) -> None: ...


class PostgresWorkOrderStore:
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url  # holds a password: never logged, never in errors

    async def insert(self, order: WorkOrder) -> None:
        await asyncio.to_thread(self._insert, order)

    def _insert(self, order: WorkOrder) -> None:
        options = f"-c statement_timeout={STATEMENT_TIMEOUT_MS}"
        try:
            with (
                psycopg.connect(
                    self._database_url, connect_timeout=CONNECT_TIMEOUT_S, options=options
                ) as connection,
                connection.cursor() as cursor,
            ):
                cursor.execute(ROLE_QUERY)
                if cursor.fetchone() != (WRITER_ROLE, False):
                    raise UnexpectedWriterRoleError
                cursor.execute(
                    INSERT_QUERY,
                    {
                        "robot_id": order.robot_id,
                        "summary": order.summary,
                        "priority": order.priority,
                        "proposed_by": order.proposed_by_sub_hash,
                        "approved_by": order.approved_by_sub_hash,
                        "tool_use_id": order.tool_use_id,
                    },
                )
            # Leaving the `connect` block commits the transaction.
        except Exception as error:
            _log.warning(
                "work order store unavailable",
                extra={"fields": {"error_class": type(error).__name__}},
            )
            raise WorkOrderStoreUnavailableError(type(error).__name__) from None

"""INSERT-only adapter of `fleet_agent.maintenance_work_order`: the agent's only write (ADR-0020).

The data sink behind `propose_maintenance`, reached ONLY on the resume of an approved proposal,
never on a model decision. Same recipe as `maintenance_store.py`, read side by side:

- ONE fixed statement (`INSERT_QUERY`), logged in as `fleet_agent_work_order_writer` (INSERT on
  this table only), so no `RETURNING` (it would need SELECT).
- `ON CONFLICT DO NOTHING` on (proposer, tool-use id): a replayed approval is a no-op.
- `current_user` checked first; any failure becomes `WorkOrderStoreUnavailableError` (class only).
"""

import asyncio
from dataclasses import dataclass
from typing import Protocol

import psycopg

from ...config.json_logs import get_logger
from ...config.store_roles import WRITER_ROLE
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

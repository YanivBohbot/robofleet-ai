"""Per-request context: what the tools need that the model must NEVER see (the caller's token).

The routes build one `FleetRequest` per request (`api/resources.py`); it also collects what the
API reports back (tools used, a backend failure that must become 401 / 503, the decision).

Strands concept: `invocation_state`. The dict given to `agent.stream_async(...,
invocation_state={"fleet_request": request})` reaches every `@tool(context=True)` as
`tool_context.invocation_state` and every hook event, but never a message, so the model cannot
read the token or pick another one (strands 1.70.0, `strands/types/tools.py` `ToolContext`).

- `may_approve` (ADR-0020) is set only by the approve route after the backend's role check: the
  second lock on the work-order insert. The tool records what it did in `decision`, which the
  route reports, never the model's wording of it.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from ..tools.backend.backend_client import BackendClient, BackendError
from ..tools.kafka.kafka_reader import TelemetrySource
from ..tools.mcp.server import McpServer
from ..tools.sql.maintenance_store import MaintenanceStore
from ..tools.sql.work_order_store import WorkOrderStore

INVOCATION_STATE_KEY = "fleet_request"
MAX_TOOL_CALLS = 6


@dataclass(frozen=True)
class Decision:
    """What `propose_maintenance` did with a human decision: code facts, not model text."""

    decision: Literal["approve", "reject"]
    robot_id: str
    work_order_created: bool
    summary: str = field(repr=False)  # only to answer in the proposal's language


@dataclass
class FleetRequest:
    """Never serialized, never shown to the model. `repr` hides the token."""

    backend: BackendClient
    token: str = field(repr=False)
    correlation_id: str
    maintenance: MaintenanceStore | None  # None when FLEET_AGENT_DATABASE_URL is not set
    telemetry: TelemetrySource
    work_orders: WorkOrderStore | None = None  # None: the copilot is off (no proposal tool)
    mcp_server: McpServer | None = None  # `middleware/mcp_restart.py` restarts it; None: no MCP
    user_hash: str | None = None  # `memory/session_ids.py` user_hash of the caller's `sub`
    role: str | None = None  # the caller's current role, as the backend gave it
    # The display preferences the user's message asks to change, set by the chat route only
    # (`guardrails/preference_request.py`): `set_user_preference` may write these fields.
    preference_fields: frozenset[str] = frozenset()
    may_approve: bool = False  # True only on an approval the backend's role check allowed
    proposal_made: bool = False  # one proposal per run: a second one in the run is refused
    decision: Decision | None = None  # set by the proposal tool once a human decision applied
    max_tool_calls: int = MAX_TOOL_CALLS
    tools_used: list[str] = field(default_factory=list)  # the tools that succeeded, once each
    tool_calls_spent: int = 0
    # Set by `middleware/backend_errors.py` when the backend refused the token or was down during
    # a tool call; the API maps it to 401/503.
    failure: BackendError | None = None

    def take_budget(self) -> bool:
        """Count one tool call; False when this request's budget is spent."""
        if self.tool_calls_spent >= self.max_tool_calls:
            return False
        self.tool_calls_spent += 1
        return True


def fleet_request_from(invocation_state: Mapping[str, Any]) -> FleetRequest:
    """The request object Strands passed along. A missing one is a programming error."""
    request = invocation_state.get(INVOCATION_STATE_KEY)
    if not isinstance(request, FleetRequest):
        raise RuntimeError("fleet_request missing from invocation_state")
    return request

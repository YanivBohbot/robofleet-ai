"""Per-request context: what the tools need that the model must NEVER see (the caller's token).

Role in the architecture: the bridge between the HTTP request and the tools. The chat pipeline
builds one `FleetRequest` per question and passes it to Strands as
`agent.invoke_async(..., invocation_state={"fleet_request": request})`. Strands hands the same
dict to every tool decorated with `@tool(context=True)` (as `tool_context.invocation_state`) and
to every hook event (`event.invocation_state`). It is never put in a message, so the model cannot
read the token or choose another one: the tools always act with the caller's own identity and
role, and the backend stays the only authority. (Checked in strands 1.69.0:
`strands/types/tools.py` ToolContext, `strands/hooks/events.py` BeforeToolCallEvent.)

The object also collects what the API reports back: the tools used, and a backend failure that
must become a 401 or 503 instead of a model answer.

For the maintenance copilot (ADR-0020) it carries the caller's `user_hash` and `may_approve`.
Only the approve route sets `may_approve`, after the backend reported an allowed role: it is the
second lock on the work-order insert, after the interrupt response that only that route builds.
The tool writes what it did into `decision` (a `Decision`): the approve route reports THAT to the
client as `decision_outcome`, never the model's wording of it (security review, ADR-0020).
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from ..tools.api.backend_client import BackendClient, BackendError
from ..tools.sql.maintenance_store import MaintenanceStore
from ..tools.sql.work_order_store import WorkOrderStore
from ..tools.streaming.kafka_reader import TelemetrySource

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
    user_hash: str | None = None  # `memory/session_ids.py` user_hash of the caller's `sub`
    may_approve: bool = False  # True only on an approval the backend's role check allowed
    proposal_made: bool = False  # one proposal per run: a second one in the run is refused
    decision: Decision | None = None  # set by the proposal tool once a human decision applied
    max_tool_calls: int = MAX_TOOL_CALLS
    tools_used: list[str] = field(default_factory=list)
    tool_calls_spent: int = 0
    # Set by a tool when the backend refused the token or was down; the API maps it to 401/503.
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

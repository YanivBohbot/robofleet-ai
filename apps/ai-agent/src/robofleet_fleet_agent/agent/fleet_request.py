"""One question, as the tools see it: the caller's token and role, and the data sources.

The model must NEVER see it. `api/shared_resources.py` builds one per request, every tool reads it,
and it collects what the API reports back: the tools used, a failure of the backend, the decision.

Strands concept: `invocation_state`. The dict given to `agent.stream_async(...,
invocation_state={"fleet_request": request})` reaches every `@tool(context=True)` and every hook,
but never a message: the model can neither read the token nor pick another one.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from .tools.data_sources import (
    BackendError,
    FleetBackend,
    MaintenanceStore,
    RestartableServer,
    TelemetrySource,
    WorkOrderStore,
)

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

    backend: FleetBackend
    token: str = field(repr=False)
    correlation_id: str
    maintenance: MaintenanceStore | None  # None when FLEET_AGENT_DATABASE_URL is not set
    telemetry: TelemetrySource
    work_orders: WorkOrderStore | None = None  # None: the copilot is off (no proposal tool)
    mcp_server: RestartableServer | None = None  # `tools/incident_notes/`; None: no notes
    user_hash: str | None = None  # `user_hash` of the caller's id (`tools/maintenance/`)
    role: str | None = None  # the caller's current role, as the backend gave it
    # The display preferences the user's message asks to change, set by the chat route only
    # (`safety/preference_request.py`): `set_user_preference` may write these fields.
    preference_fields: frozenset[str] = frozenset()
    may_approve: bool = False  # True only on an approval the backend's role check allowed
    proposal_made: bool = False  # one proposal per run: a second one in the run is refused
    decision: Decision | None = None  # set by the proposal tool once a human decision applied
    max_tool_calls: int = MAX_TOOL_CALLS
    tools_used: list[str] = field(default_factory=list)  # the tools that succeeded, once each
    tool_calls_spent: int = 0
    # Set by `middleware/failed_tool_calls.py` when the backend refused the token or was down
    # during a tool call; the API maps it to 401/503.
    failure: BackendError | None = None

    # The reads of the backend: they add the token, so a tool never handles it.

    async def robot(self, robot_id: str) -> dict[str, Any] | None:
        """The registry entry of one robot, or None when it is not registered."""
        return await self.backend.robot(
            token=self.token, correlation_id=self.correlation_id, robot_id=robot_id
        )

    async def robot_live(self, robot_id: str) -> dict[str, Any] | None:
        """The live state of one robot, or None when it is not registered."""
        return await self.backend.robot_live(
            token=self.token, correlation_id=self.correlation_id, robot_id=robot_id
        )

    async def fleet_live(self, site_id: str | None) -> dict[str, Any]:
        """The live state of every robot, or of one site."""
        return await self.backend.fleet_live(
            token=self.token, correlation_id=self.correlation_id, site_id=site_id
        )

    async def robots_page(
        self, *, site_id: str | None, model: str | None, cursor: str | None, limit: int
    ) -> dict[str, Any]:
        """One page of the registry; `cursor` is the `next_cursor` of the page before."""
        return await self.backend.robots_page(
            token=self.token,
            correlation_id=self.correlation_id,
            site_id=site_id,
            model=model,
            cursor=cursor,
            limit=limit,
        )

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

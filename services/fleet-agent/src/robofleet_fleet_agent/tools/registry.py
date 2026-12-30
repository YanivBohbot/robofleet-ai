"""The tool registry: the ONLY tools the agent may call, and the allow-list derived from it.

`agent/build_agent.py` gives `ALL_TOOLS` to the agent, and `safety/tool_guard.py` cancels any
call whose name is not allowed (defence in depth). Every tool in `ALL_TOOLS` is read-only.

Strands concept: a tool is an `AgentTool` (what `@tool` and `MCPClient` both produce); the agent
offers its `tool_name` and spec to the model.

- `PROPOSAL_TOOL` (ADR-0020) may PROPOSE a work order, written only after a human approves it.
  The agent gets it only when the user can approve the proposal, later (`agent/run_agent.py`
  `can_propose`: an approver role, work-order store set).
- `PREFERENCE_TOOL` (ADR-0024) saves the user's own display preferences, without approval. The
  agent gets it only when the user's message asks for it (`can_set_preferences`).
- `allowed_tool_names` is the one place that adds the MCP tools listed at startup.
"""

from collections.abc import Sequence

from strands.types.tools import AgentTool

from .backend.fleet_health import get_maintenance_watchlist
from .backend.fleet_live import get_fleet_live_state, get_robot_live_state
from .backend.robot_registry import list_registered_robots
from .maintenance.maintenance_history import get_maintenance_history
from .maintenance.propose_maintenance import propose_maintenance
from .preferences.user_preference import set_user_preference
from .telemetry.telemetry_trends import get_telemetry_trend

ALL_TOOLS: list[AgentTool] = [
    get_fleet_live_state,
    get_robot_live_state,
    list_registered_robots,
    get_maintenance_watchlist,
    get_maintenance_history,
    get_telemetry_trend,
]
ALLOWED_TOOL_NAMES = frozenset(tool.tool_name for tool in ALL_TOOLS)

PROPOSAL_TOOL: AgentTool = propose_maintenance
PREFERENCE_TOOL: AgentTool = set_user_preference


def writing_tools(*, propose: bool, preferences: bool) -> list[AgentTool]:
    """The tools that are not read-only, each only when this run may have it."""
    proposal = [PROPOSAL_TOOL] if propose else []
    return [*proposal, *([PREFERENCE_TOOL] if preferences else [])]


def allowed_tool_names(
    mcp_tools: Sequence[AgentTool] = (), *, propose: bool, preferences: bool
) -> frozenset[str]:
    """Our read-only tools, the MCP tools, and the writing tools that are offered."""
    extra = [*mcp_tools, *writing_tools(propose=propose, preferences=preferences)]
    return ALLOWED_TOOL_NAMES | {tool.tool_name for tool in extra}

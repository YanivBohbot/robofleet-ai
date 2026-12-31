"""The list of the tools: the only ones the agent may call.

`agent/build_agent.py` gives them to the agent, and `agent/hooks/tool_guard.py` cancels any other
name.

Strands concept: a tool is an `AgentTool`, whether it comes from `@tool` or from an `MCPClient`. The
agent offers its name and its description to the model.

- `ALL_TOOLS`: they only read, and every question gets them.
- `PROPOSAL_TOOL` and `PREFERENCE_TOOL` write, and are offered only under a condition
  (`can_propose` and `can_set_preferences`, `agent/run_agent.py`).
"""

from collections.abc import Sequence

from strands.types.tools import AgentTool

from .backend.live_state_tools import get_fleet_live_state, get_robot_live_state
from .backend.maintenance_watchlist import get_maintenance_watchlist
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

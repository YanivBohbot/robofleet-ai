"""The tool registry: the ONLY tools the agent may call, and the allow-list derived from it.

Role in the architecture: `agents/builder.py` gives `ALL_TOOLS` to the Strands `Agent`,
and `hooks/tool_guard.py` cancels any call whose name is not in `ALLOWED_TOOL_NAMES` (defense in
depth: even a tool that slipped into the agent by mistake could not run). Every tool in
`ALL_TOOLS` is read-only; no tool commands anything (CLAUDE.md constraint 3).

`PROPOSAL_TOOL` (ADR-0020) is apart: it may PROPOSE a maintenance work order, which is written
only after a human approves it (a Strands interrupt). The agent gets it, and the guard allows it,
only when the proposal can be resumed later: the user's memory is on and the work-order store is
configured, and the caller's token has a `sub` (`agents/fleet_assistant.py` `can_propose`).

`allowed_tool_names` is the one place that combines them with the MCP tools listed at startup:
the agent's tool guard and audit hook, the startup log line and the streaming route's public
`tool` events all use it.
"""

from collections.abc import Sequence

from strands.types.tools import AgentTool

from .api.fleet_health import get_maintenance_watchlist
from .api.fleet_live import get_fleet_live_state, get_robot_live_state
from .api.robot_registry import list_registered_robots
from .sql.maintenance_history import get_maintenance_history
from .sql.propose_maintenance import propose_maintenance
from .streaming.telemetry_trends import get_telemetry_trend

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


def allowed_tool_names(mcp_tools: Sequence[AgentTool] = (), *, propose: bool) -> frozenset[str]:
    """Our read-only tools, the MCP tools, and the proposal tool when it is offered."""
    proposal = {PROPOSAL_TOOL.tool_name} if propose else set()
    return ALLOWED_TOOL_NAMES | {tool.tool_name for tool in mcp_tools} | proposal

"""The tool registry: the ONLY tools the agent may call, and the allow-list derived from it.

`agents/create_agent.py` gives `ALL_TOOLS` to the agent, and `hooks/tool_guard.py` cancels any
call whose name is not allowed (defence in depth). Every tool in `ALL_TOOLS` is read-only.

Strands concept: a tool is an `AgentTool` (what `@tool` and `MCPClient` both produce); the agent
offers its `tool_name` and spec to the model.

- `PROPOSAL_TOOL` (ADR-0020) may PROPOSE a work order, written only after a human approves it.
  The agent gets it only when the proposal can be resumed later (`agents/run_agent.py`
  `can_propose`: memory on, work-order store set, a token `sub`).
- `allowed_tool_names` is the one place that adds the MCP tools listed at startup.
"""

from collections.abc import Sequence

from strands.types.tools import AgentTool

from .backend.fleet_health import get_maintenance_watchlist
from .backend.fleet_live import get_fleet_live_state, get_robot_live_state
from .backend.robot_registry import list_registered_robots
from .kafka.telemetry_trends import get_telemetry_trend
from .sql.maintenance_history import get_maintenance_history
from .sql.propose_maintenance import propose_maintenance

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

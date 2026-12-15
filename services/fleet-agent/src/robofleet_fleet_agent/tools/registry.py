"""The tool registry: the ONLY tools the agent may call, and the allow-list derived from it.

Role in the architecture: `agents/fleet_assistant.py` gives `ALL_TOOLS` to the Strands `Agent`,
and `hooks/tool_guard.py` cancels any call whose name is not in `ALLOWED_TOOL_NAMES` (defense in
depth: even a tool that slipped into the agent by mistake could not run). Every tool in
`ALL_TOOLS` is read-only; no tool commands anything (CLAUDE.md constraint 3).

`PROPOSAL_TOOL` (ADR-0020) is apart: it may PROPOSE a maintenance work order, which is written
only after a human approves it (a Strands interrupt). The agent gets it, and the guard allows it,
only when the proposal can be resumed later: the user's memory is on and the work-order store is
configured (`agents/fleet_assistant.py`).
"""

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

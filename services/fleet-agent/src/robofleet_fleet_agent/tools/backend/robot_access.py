"""Access check shared by the SQL and Kafka tools: may the CALLER see this robot at all?

Those tools read stores the backend does not guard, so before reading they ask the backend
`GET /api/v1/robots/{robot_id}` with the caller's own token. The backend stays the only authority
(ADR-0011): a future per-site rule there applies here with no change.

Strands concept: `ToolContext`, which gives the caller's request (`invocation_state`) and the agent
(`agent.state`). A backend error raised here leaves the tool and is mapped by
`middleware/backend_errors.py`.

- Fails closed: 404 "robot not found" (returned here), 403 "forbidden", nothing read and the run
  goes on; 401 or backend down: the whole request stops (401 or 503).
- A 200 confirms the robot and its site: both are remembered in the agent state here
  (`context/agent_state.py`), so they stay if the SQL or Kafka read that follows fails.
- The MongoDB MCP tools have no such check: an accepted residual while every role may read every
  robot and the notes are fictional (ADR-0019, M1).
"""

from typing import Any

from strands import ToolContext

from ...context.agent_state import add_recent_robot, set_current_site
from ...context.request_context import fleet_request_from
from ...context.tool_data import render_tool_error


async def robot_access_error(
    tool_context: ToolContext, robot_id: str, source: str
) -> dict[str, Any] | None:
    """None when the caller may see `robot_id` (already validated); else the tool's answer.

    Raises the `BackendError` of a refused or failed check, so the caller reads nothing."""
    request = fleet_request_from(tool_context.invocation_state)
    robot = await request.backend.robot(
        token=request.token, correlation_id=request.correlation_id, robot_id=robot_id
    )
    if robot is None:
        return render_tool_error(source, f"robot not found: no registered robot {robot_id}")
    add_recent_robot(tool_context.agent, robot_id)
    set_current_site(tool_context.agent, robot.get("site_id"))
    return None

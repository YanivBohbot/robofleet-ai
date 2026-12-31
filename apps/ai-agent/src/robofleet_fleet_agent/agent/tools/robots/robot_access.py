"""May the CALLER see this robot at all? Asked by the tools that read PostgreSQL or Kafka.

The backend does not guard those stores, so they first ask it `GET /api/v1/robots/{robot_id}` with
the caller's own token: it stays the only authority (ADR-0011).

Strands concept: `ToolContext`, which gives the caller's request (`invocation_state`) and the agent
(`agent.state`).

- 404: "robot not found", returned here. Any other refusal is raised, and mapped by
  `agent/middleware/failed_tool_calls.py`. Either way, nothing is read.
- A 200 confirms the robot and its site: both are remembered here (`agent/state/update_state.py`),
  even if the read that follows fails.
"""

from typing import Any

from strands import ToolContext

from ...fleet_request import fleet_request_from
from ...state.update_state import add_recent_robot, set_current_site
from ..mark_as_data import render_tool_error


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

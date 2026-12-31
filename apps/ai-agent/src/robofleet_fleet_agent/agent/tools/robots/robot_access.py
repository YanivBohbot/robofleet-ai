"""May the CALLER see this robot at all? Asked by the tools that read PostgreSQL or Kafka.

The backend does not guard those stores, so they first ask it `GET /api/v1/robots/{robot_id}` with
the caller's own token: it stays the only authority (ADR-0011).

Strands concept: `ToolContext`, which gives the caller's request (`invocation_state`) and the agent
(`agent.state`).

- Any refusal is raised, so the tool stops before it reads anything: `ToolError` when the robot is
  not registered, a `BackendError` for the rest (`agent/middleware/failed_tool_calls.py`).
- A 200 confirms the robot and its site: both are remembered here (`agent/state/update_state.py`),
  even if the read that follows fails.
"""

from strands import ToolContext

from ...fleet_request import fleet_request_from
from ...state.update_state import add_recent_robot, set_current_site
from ..check_arguments import ToolError


async def check_robot_access(tool_context: ToolContext, robot_id: str) -> None:
    """Raise unless the caller may see `robot_id` (already checked by `checked_robot_id`)."""
    request = fleet_request_from(tool_context.invocation_state)
    robot = await request.robot(robot_id)
    if robot is None:
        raise ToolError(f"robot not found: no registered robot {robot_id}")
    add_recent_robot(tool_context.agent, robot_id)
    set_current_site(tool_context.agent, robot.get("site_id"))

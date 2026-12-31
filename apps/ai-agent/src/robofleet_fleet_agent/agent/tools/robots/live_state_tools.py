"""Tools: the live state of the whole fleet, and of one robot.

A good example to copy for a new tool. It reads from top to bottom: get the request, check the
arguments, read the data with the CALLER's token, remember, return known fields as `<tool_data>`.

Strands concept: `@tool(context=True)`. Strands builds the tool's description from the signature and
the docstring, which the model reads. `tool_context` is given by Strands and is NOT part of that
description, so the model cannot see it or fill it in.

A tool that cannot answer raises: `ToolError`, or the error of the backend.
`agent/middleware/failed_tool_calls.py` decides what the model is told.
"""

from typing import Any

from strands import ToolContext, tool

from ...fleet_request import fleet_request_from
from ...state.update_state import add_recent_robot, set_current_site
from ..check_arguments import ToolError, checked_optional_id, checked_robot_id
from ..mark_as_data import render_tool_data
from .clean_backend_records import (
    TIMESTAMP_PATTERN,
    fleet_summary,
    sanitize_items,
    sanitize_live_state,
)

FLEET_LIVE_SOURCE = "GET /api/v1/robots/live"


def fleet_live_data(body: dict[str, Any]) -> dict[str, Any]:
    """Allow-listed snapshot + computed summary. Shared with `maintenance_watchlist.py`."""
    items, dropped = sanitize_items(body.get("items"), sanitize_live_state)
    generated_at = body.get("generated_at")
    generated_at_ok = (
        isinstance(generated_at, str) and TIMESTAMP_PATTERN.fullmatch(generated_at) is not None
    )
    data: dict[str, Any] = {
        "generated_at": generated_at if generated_at_ok else None,
        "summary": fleet_summary(items),
        "robots": items,
        "robots_total": len(items),
    }
    if generated_at is not None and not generated_at_ok:
        data["invalid_fields"] = ["generated_at"]
    if dropped:
        data["robots_dropped_invalid_id"] = dropped
    return data


@tool(context=True)
async def get_fleet_live_state(tool_context: ToolContext, site_id: str | None = None) -> str:
    """Latest live state of every registered robot, with a summary.

    Returns each robot's connectivity, operational_status (IDLE, MOVING, EXECUTING_MISSION,
    CHARGING, ERROR, EMERGENCY_STOPPED, MAINTENANCE), pose (x_m, y_m, yaw_rad in the map frame),
    battery_percentage, charging, temperature_c, mission_id, mission_progress_percent and
    last_seen_at (simulated time). The summary gives counts per status and connectivity, the
    lowest battery and the highest temperature. Use it for fleet-wide questions.

    Args:
        site_id: Optional site filter, e.g. "warehouse-1". Leave empty for every site.
    """
    request = fleet_request_from(tool_context.invocation_state)
    site_id = checked_optional_id(site_id, "site_id")
    data = fleet_live_data(await request.fleet_live(site_id))
    if data["robots"]:  # an unknown site also answers 200, with no robot
        set_current_site(tool_context.agent, site_id)
    return render_tool_data(FLEET_LIVE_SOURCE, data, list_key="robots")


@tool(context=True)
async def get_robot_live_state(robot_id: str, tool_context: ToolContext) -> str:
    """Latest live state of one robot: connectivity, operational_status, pose (x_m, y_m, yaw_rad,
    map frame), battery_percentage, charging, temperature_c, mission, last_seen_at (simulated
    time).

    Args:
        robot_id: The robot id, e.g. "rbt-sim-amr-0003" (lower case, starts with "rbt-").
    """
    request = fleet_request_from(tool_context.invocation_state)
    robot_id = checked_robot_id(robot_id)
    robot = await request.robot_live(robot_id)
    if robot is None:
        raise ToolError(f"robot not found: no registered robot {robot_id}")
    add_recent_robot(tool_context.agent, robot_id)
    clean = sanitize_live_state(robot)
    if clean is None:
        raise ToolError("the backend returned invalid data for this robot")
    return render_tool_data(f"GET /api/v1/robots/{robot_id}/live", {"robot": clean})

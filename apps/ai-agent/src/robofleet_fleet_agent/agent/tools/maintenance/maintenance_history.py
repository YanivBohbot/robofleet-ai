"""Tool: the maintenance history of one robot, from the agent's own table (fictional demo data).

The model picks a robot id and a count, both checked here; the query is fixed
(`maintenance_store.py`).

Strands concept: a `@tool(context=True)` function; the caller's token and the SQL store come from
`tool_context.invocation_state` (`agent/fleet_request.py`).
"""

from typing import Any

from strands import ToolContext, tool

from ...fleet_request import fleet_request_from
from ..check_arguments import ToolError, checked_robot_id
from ..data_sources import MaintenanceEvent, MaintenanceStoreUnavailableError
from ..mark_as_data import render_tool_data
from ..robots.robot_access import check_robot_access

MAX_EVENTS = 20
MAX_SUMMARY_CHARS = 200
SOURCE = "fleet_agent.maintenance_event"


def event_record(event: MaintenanceEvent) -> dict[str, Any]:
    return {
        "occurred_at": event.occurred_at.isoformat(),
        "kind": event.kind,
        "summary": event.summary[:MAX_SUMMARY_CHARS],
        "performed_by": event.performed_by[:64],
        "demo_data": event.demo_data,  # the row's own column, never assumed
    }


@tool(context=True)
async def get_maintenance_history(robot_id: str, tool_context: ToolContext, limit: int = 10) -> str:
    """Past maintenance events of one robot, newest first: when (occurred_at), what kind
    (inspection, battery_replacement, motor_service, firmware_update, calibration, repair), a
    short summary and who performed it. Demo data: the records are fictional.

    Args:
        robot_id: The robot id, e.g. "rbt-sim-amr-0002" (lower case, starts with "rbt-").
        limit: How many events to return, 1 to 20 (default 10).
    """
    request = fleet_request_from(tool_context.invocation_state)
    robot_id = checked_robot_id(robot_id)
    limit = min(max(limit, 1), MAX_EVENTS)
    if request.maintenance is None:
        raise ToolError("maintenance history is not configured")
    await check_robot_access(tool_context, robot_id)
    try:
        events = await request.maintenance.recent_events(robot_id, limit)
    except MaintenanceStoreUnavailableError:
        raise ToolError("maintenance history is unavailable right now") from None
    data = {
        "robot_id": robot_id,
        "events": [event_record(event) for event in events],
        "events_returned": len(events),
    }
    return render_tool_data(SOURCE, data, list_key="events")

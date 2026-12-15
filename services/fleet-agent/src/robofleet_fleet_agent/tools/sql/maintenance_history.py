"""Tool: the maintenance history of one robot, from the agent's own table (fictional demo data).

Role in the architecture: shows a SQL-backed tool done safely. The model picks a robot id and a
count, both validated here; the query itself is fixed and parameterized in `maintenance_store.py`.
The rows are the agent's OWN data (schema `fleet_agent`, seeded with clearly fictional demo
events); the backend has no maintenance API yet. Free-text columns are still treated as
untrusted: each `summary` is cut to `MAX_SUMMARY_CHARS` and everything is wrapped in
`<tool_data>`.

Access: before any query, `tools/api/robot_access.py` asks the backend whether the CALLER may see
this robot (`GET /api/v1/robots/{robot_id}` with the caller's token); nothing is read otherwise.

An unreachable database is NOT a whole-request failure: the tool answers "maintenance history is
unavailable" and the model can still answer with the other tools.
"""

from typing import Any

from strands import ToolContext, tool

from ...context.request_context import fleet_request_from
from ...context.tool_data import render_tool_data, render_tool_error
from ..api.robot_access import robot_access_error
from ..validation import normalize_robot_id
from .maintenance_store import MaintenanceEvent, MaintenanceStoreUnavailableError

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
async def get_maintenance_history(
    robot_id: str, tool_context: ToolContext, limit: int = 10
) -> str | dict[str, Any]:
    """Past maintenance events of one robot, newest first: when (occurred_at), what kind
    (inspection, battery_replacement, motor_service, firmware_update, calibration, repair), a
    short summary and who performed it. Demo data: the records are fictional.

    Args:
        robot_id: The robot id, e.g. "rbt-sim-amr-0002" (lower case, starts with "rbt-").
        limit: How many events to return, 1 to 20 (default 10).
    """
    request = fleet_request_from(tool_context.invocation_state)
    candidate = normalize_robot_id(robot_id)
    if candidate is None:
        return render_tool_error(SOURCE, "invalid robot_id format: expected rbt-sim-amr-0003")
    if request.maintenance is None:
        return render_tool_error(SOURCE, "maintenance history is not configured")
    denied = await robot_access_error(request, tool_context, candidate, SOURCE)
    if denied is not None:
        return denied
    count = min(max(limit, 1), MAX_EVENTS)
    try:
        events = await request.maintenance.recent_events(candidate, count)
    except MaintenanceStoreUnavailableError:
        return render_tool_error(SOURCE, "maintenance history is unavailable right now")
    data = {
        "robot_id": candidate,
        "events": [event_record(event) for event in events],
        "events_returned": len(events),
    }
    return render_tool_data(SOURCE, data, list_key="events")

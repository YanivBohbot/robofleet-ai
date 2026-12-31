"""Tool: how one robot's battery and temperature changed over the last few minutes (Kafka).

Strands concept: a `@tool(context=True)` function; the caller's token and the Kafka source come
from `tool_context.invocation_state` (`agent/fleet_request.py`).

Kafka holds every robot, so `check_robot_access` first asks the backend whether the CALLER may see
this one, and raises if not.
"""

from strands import ToolContext, tool

from ...fleet_request import fleet_request_from
from ...state.update_state import set_trend_minutes
from ..check_arguments import ToolError, checked_robot_id
from ..data_sources import TelemetryUnavailableError
from ..mark_as_data import render_tool_data
from ..robots.robot_access import check_robot_access
from .kafka_reader import TELEMETRY_TOPIC
from .trend_math import summarize_trend

MIN_MINUTES = 1
MAX_MINUTES = 15
SOURCE = f"kafka {TELEMETRY_TOPIC}"


@tool(context=True)
async def get_telemetry_trend(robot_id: str, tool_context: ToolContext, minutes: int = 5) -> str:
    """Trend of one robot's battery_percentage and temperature_c over the last N minutes, from
    the telemetry stream: first, last, min, max, change and change per minute, plus the
    operational statuses seen. Use it for questions like "is robot 2 draining fast?" or "is
    robot 5 heating up?". Times are the stream's wall-clock times.

    Args:
        robot_id: The robot id, e.g. "rbt-sim-amr-0002" (lower case, starts with "rbt-").
        minutes: Window length in minutes, 1 to 15 (default 5).
    """
    request = fleet_request_from(tool_context.invocation_state)
    robot_id = checked_robot_id(robot_id)
    minutes = min(max(minutes, MIN_MINUTES), MAX_MINUTES)
    await check_robot_access(tool_context, robot_id)
    try:
        window = await request.telemetry.read_window(robot_id, minutes)
    except TelemetryUnavailableError:
        raise ToolError("telemetry history is unavailable right now") from None
    set_trend_minutes(tool_context.agent, minutes)
    data = {
        "robot_id": robot_id,
        "window_minutes": minutes,
        "partial_window": window.capped,
        "records_scanned": window.records_scanned,
        "invalid_records_skipped": window.invalid_records,
        "trend": summarize_trend(window.samples),
    }
    return render_tool_data(SOURCE, data)

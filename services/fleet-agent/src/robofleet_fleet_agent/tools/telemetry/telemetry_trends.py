"""Tool: how one robot's battery and temperature changed over the last few minutes (Kafka).

Reads `robot.telemetry.v1` through `kafka_reader.py` (no consumer group, no commit, bounded) and
summarizes the window with `trend_math.py`. Read-only analytics, never a control loop
(CLAUDE.md constraint 1).

Strands concept: a `@tool(context=True)` function; the caller's token and the Kafka source come
from `tool_context.invocation_state` (`tools/fleet_request.py`).

- The topic holds every robot, so `tools/backend/robot_access.py` first asks the backend whether
  the CALLER may see this robot; nothing is read otherwise.
- An unreachable broker is not a request failure: the tool answers "unavailable" as data.
"""

from typing import Any

from strands import ToolContext, tool

from ...config.id_formats import normalize_robot_id
from ...memory.agent_state import set_trend_minutes
from ..backend.robot_access import robot_access_error
from ..data_sources import TelemetryUnavailableError
from ..fleet_request import fleet_request_from
from ..tool_data import render_tool_data, render_tool_error
from .kafka_reader import TELEMETRY_TOPIC
from .trend_math import summarize_trend

MIN_MINUTES = 1
MAX_MINUTES = 15
SOURCE = f"kafka {TELEMETRY_TOPIC}"


@tool(context=True)
async def get_telemetry_trend(
    robot_id: str, tool_context: ToolContext, minutes: int = 5
) -> str | dict[str, Any]:
    """Trend of one robot's battery_percentage and temperature_c over the last N minutes, from
    the telemetry stream: first, last, min, max, change and change per minute, plus the
    operational statuses seen. Use it for questions like "is robot 2 draining fast?" or "is
    robot 5 heating up?". Times are the stream's wall-clock times.

    Args:
        robot_id: The robot id, e.g. "rbt-sim-amr-0002" (lower case, starts with "rbt-").
        minutes: Window length in minutes, 1 to 15 (default 5).
    """
    request = fleet_request_from(tool_context.invocation_state)
    candidate = normalize_robot_id(robot_id)
    if candidate is None:
        return render_tool_error(SOURCE, "invalid robot_id format: expected rbt-sim-amr-0003")
    denied = await robot_access_error(tool_context, candidate, SOURCE)
    if denied is not None:
        return denied
    window_minutes = min(max(minutes, MIN_MINUTES), MAX_MINUTES)
    try:
        window = await request.telemetry.read_window(candidate, window_minutes)
    except TelemetryUnavailableError:
        return render_tool_error(SOURCE, "telemetry history is unavailable right now")
    set_trend_minutes(tool_context.agent, window_minutes)
    data = {
        "robot_id": candidate,
        "window_minutes": window_minutes,
        "partial_window": window.capped,
        "records_scanned": window.records_scanned,
        "invalid_records_skipped": window.invalid_records,
        "trend": summarize_trend(window.samples),
    }
    return render_tool_data(SOURCE, data)

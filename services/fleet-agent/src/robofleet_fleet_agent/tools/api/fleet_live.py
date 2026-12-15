"""Tools: the live state of the whole fleet, and of one robot (backend `GET .../live`).

Role in the architecture: the agent's main facts. Both tools call the backend with the CALLER's
token (taken from `tool_context.invocation_state`, never from the model), keep only allow-listed
and format-checked fields (`records.py`) and return them wrapped in `<tool_data>`.

Strands concept shown here: `@tool(context=True)`. The decorator builds the tool's JSON schema
from the signature and the docstring (the `Args:` section becomes the parameter descriptions);
the `tool_context` parameter is injected by Strands and is NOT part of the schema, so the model
cannot see or fill it (strands 1.69.0, `strands/tools/decorator.py`).
"""

from typing import Any

from strands import ToolContext, tool

from ...context.request_context import fleet_request_from
from ...context.tool_data import render_tool_data, render_tool_error
from ..validation import normalize_robot_id
from .backend_client import (
    BackendAuthError,
    BackendForbiddenError,
    BackendRejectedError,
    BackendUnavailableError,
)
from .backend_failure import forbidden_tool_error, stop_for_backend_failure
from .records import (
    ASCII_ID_PATTERN,
    TIMESTAMP_PATTERN,
    fleet_summary,
    sanitize_items,
    sanitize_live_state,
)

FLEET_LIVE_SOURCE = "GET /api/v1/robots/live"


def optional_ascii_id(value: str | None) -> tuple[str | None, bool]:
    """(normalized value, ok). An empty string means "not given" (models sometimes send it)."""
    if value is None or value.strip() == "":
        return None, True
    value = value.strip()
    return value, ASCII_ID_PATTERN.fullmatch(value) is not None


def fleet_live_data(body: dict[str, Any]) -> dict[str, Any]:
    """Allow-listed snapshot + computed summary. Shared with `fleet_health.py`."""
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
async def get_fleet_live_state(
    tool_context: ToolContext, site_id: str | None = None
) -> str | dict[str, Any]:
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
    site, ok = optional_ascii_id(site_id)
    if not ok:
        return render_tool_error(FLEET_LIVE_SOURCE, "invalid site_id format")
    try:
        body = await request.backend.fleet_live(
            token=request.token, correlation_id=request.correlation_id, site_id=site
        )
    except BackendRejectedError:
        return render_tool_error(FLEET_LIVE_SOURCE, "the backend rejected the parameters")
    except BackendForbiddenError:
        return forbidden_tool_error(FLEET_LIVE_SOURCE)
    except (BackendAuthError, BackendUnavailableError) as error:
        return stop_for_backend_failure(request, tool_context, error, FLEET_LIVE_SOURCE)
    return render_tool_data(FLEET_LIVE_SOURCE, fleet_live_data(body), list_key="robots")


@tool(context=True)
async def get_robot_live_state(robot_id: str, tool_context: ToolContext) -> str | dict[str, Any]:
    """Latest live state of one robot: connectivity, operational_status, pose (x_m, y_m, yaw_rad,
    map frame), battery_percentage, charging, temperature_c, mission, last_seen_at (simulated
    time).

    Args:
        robot_id: The robot id, e.g. "rbt-sim-amr-0003" (lower case, starts with "rbt-").
    """
    request = fleet_request_from(tool_context.invocation_state)
    candidate = normalize_robot_id(robot_id)
    if candidate is None:
        return render_tool_error(
            "GET /api/v1/robots/{robot_id}/live",
            "invalid robot_id format: expected an id like rbt-sim-amr-0003",
        )
    source = f"GET /api/v1/robots/{candidate}/live"
    try:
        body = await request.backend.robot_live(
            token=request.token, correlation_id=request.correlation_id, robot_id=candidate
        )
    except BackendRejectedError:
        return render_tool_error(source, "the backend rejected the robot_id")
    except BackendForbiddenError:
        return forbidden_tool_error(source)
    except (BackendAuthError, BackendUnavailableError) as error:
        return stop_for_backend_failure(request, tool_context, error, source)
    if body is None:
        return render_tool_error(source, f"robot not found: no registered robot {candidate}")
    clean = sanitize_live_state(body)
    if clean is None:
        return render_tool_error(source, "the backend returned invalid data for this robot")
    return render_tool_data(source, {"robot": clean})

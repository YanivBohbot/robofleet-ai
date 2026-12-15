"""Tool: the maintenance watchlist, computed in code from the fleet's live state.

Role in the architecture: a derived view over `GET /api/v1/robots/live`. The model does not
decide which robot "needs attention": `watchlist()` applies fixed rules and the model only
reports the result. The thresholds are DISPLAY thresholds for the simulated fleet, not safety
limits: safety lives in the simulator's local safety controller (CLAUDE.md constraints 2 and 7).

Rules (one robot can match several):
- battery: critical below 15 %, low below 30 %;
- temperature: critical at or above 60 °C, warning at or above 45 °C;
- operational_status ERROR, EMERGENCY_STOPPED or MAINTENANCE;
- connectivity OFFLINE or STALE (the backend's own liveness verdict; `last_seen_at` is simulated
  time, so it is never compared with the wall clock here).
"""

from typing import Any

from strands import ToolContext, tool

from ...context.request_context import fleet_request_from
from ...context.tool_data import render_tool_data, render_tool_error
from .backend_client import (
    BackendAuthError,
    BackendForbiddenError,
    BackendRejectedError,
    BackendUnavailableError,
)
from .backend_failure import forbidden_tool_error, stop_for_backend_failure
from .fleet_live import FLEET_LIVE_SOURCE, fleet_live_data, optional_ascii_id

BATTERY_CRITICAL_PERCENT = 15.0
BATTERY_LOW_PERCENT = 30.0
TEMPERATURE_WARNING_C = 45.0
TEMPERATURE_CRITICAL_C = 60.0
ATTENTION_STATUSES = frozenset({"ERROR", "EMERGENCY_STOPPED", "MAINTENANCE"})
ATTENTION_CONNECTIVITY = frozenset({"OFFLINE", "STALE"})
CRITICAL_REASONS = frozenset(
    {"battery_critical", "temperature_critical", "status_error", "status_emergency_stopped"}
)


def watch_reasons(robot: dict[str, Any]) -> list[str]:
    """The rule names one sanitized live record matches (empty list: nothing to report)."""
    reasons: list[str] = []
    battery = robot.get("battery_percentage")
    if battery is not None:
        if battery < BATTERY_CRITICAL_PERCENT:
            reasons.append("battery_critical")
        elif battery < BATTERY_LOW_PERCENT:
            reasons.append("battery_low")
    temperature = robot.get("temperature_c")
    if temperature is not None:
        if temperature >= TEMPERATURE_CRITICAL_C:
            reasons.append("temperature_critical")
        elif temperature >= TEMPERATURE_WARNING_C:
            reasons.append("temperature_warning")
    status = robot.get("operational_status")
    if status in ATTENTION_STATUSES:
        reasons.append(f"status_{status.lower()}")
    connectivity = robot.get("connectivity")
    if connectivity in ATTENTION_CONNECTIVITY:
        reasons.append(f"connectivity_{connectivity.lower()}")
    return reasons


def watchlist(robots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Robots that need attention, critical first, then by robot id (deterministic order)."""
    entries = []
    for robot in robots:
        reasons = watch_reasons(robot)
        if not reasons:
            continue
        severity = "critical" if CRITICAL_REASONS.intersection(reasons) else "warning"
        entries.append(
            {
                "robot_id": robot["robot_id"],
                "severity": severity,
                "reasons": reasons,
                "battery_percentage": robot.get("battery_percentage"),
                "temperature_c": robot.get("temperature_c"),
                "operational_status": robot.get("operational_status"),
                "connectivity": robot.get("connectivity"),
            }
        )
    return sorted(entries, key=lambda entry: (entry["severity"] != "critical", entry["robot_id"]))


THRESHOLDS = {
    "battery_critical_below_percent": BATTERY_CRITICAL_PERCENT,
    "battery_low_below_percent": BATTERY_LOW_PERCENT,
    "temperature_warning_from_c": TEMPERATURE_WARNING_C,
    "temperature_critical_from_c": TEMPERATURE_CRITICAL_C,
}


@tool(context=True)
async def get_maintenance_watchlist(
    tool_context: ToolContext, site_id: str | None = None
) -> str | dict[str, Any]:
    """Robots that need attention now, computed from the live state with fixed display rules:
    battery critical (<15 %) or low (<30 %), temperature warning (>=45 °C) or critical (>=60 °C),
    status ERROR / EMERGENCY_STOPPED / MAINTENANCE, connectivity OFFLINE / STALE. Each entry has
    a severity (critical or warning) and the reasons. These are display thresholds of the
    simulated fleet, not safety limits.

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
    live = fleet_live_data(body)
    entries = watchlist(live["robots"])
    data = {
        "generated_at": live["generated_at"],
        "thresholds": THRESHOLDS,
        "robots_checked": live["robots_total"],
        "watchlist": entries,
        "watchlist_count": len(entries),
    }
    return render_tool_data(f"{FLEET_LIVE_SOURCE} (watchlist)", data, list_key="watchlist")

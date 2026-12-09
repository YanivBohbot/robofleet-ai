"""The agent's three tools: GET-only, read-only, with the caller's own token.

The token, the shared backend client and the correlation id travel in the per-request runtime
context (`AssistantContext`, passed to `agent.ainvoke(..., context=...)`). LangChain injects it
into the `runtime: ToolRuntime[AssistantContext]` parameter, which is hidden from the model's
tool schema: the model never sees the token and cannot choose another one.

Arguments chosen by the model are validated before any call (robot_id pattern, site and model
patterns). An invalid argument or an unknown robot is answered as data, so the model can explain
it. A backend outage or a refused token raises, and the API turns it into a 503 or a 401.

A per-request budget caps the backend calls at `MAX_TOOL_CALLS`; over it, the tool answers with
a data error and the model must answer with what it has.
"""

import time
from dataclasses import dataclass, field
from typing import Any

from langchain.tools import ToolRuntime, tool

from .backend import BackendClient, BackendRejectedError
from .logs import get_logger
from .sanitize import (
    ASCII_ID_PATTERN,
    ROBOT_ID_PATTERN,
    TIMESTAMP_PATTERN,
    fleet_summary,
    render_tool_data,
    render_tool_error,
    sanitize_items,
    sanitize_live_state,
    sanitize_robot,
)

MAX_TOOL_CALLS = 6
ROBOTS_PAGE_LIMIT = 50
MAX_ROBOT_PAGES = 4  # at most 200 registered robots per answer

_log = get_logger("tools")


@dataclass
class AssistantContext:
    """Per-request runtime context. Never serialized, never shown to the model."""

    backend: BackendClient
    token: str = field(repr=False)
    correlation_id: str
    max_tool_calls: int = MAX_TOOL_CALLS
    tools_used: list[str] = field(default_factory=list)  # every tool the agent ran, in order
    tool_calls_spent: int = 0  # the calls that reached the backend

    def record(self, tool_name: str) -> None:
        self.tools_used.append(tool_name)

    def take_budget(self) -> bool:
        """Count one backend-reaching tool call; False when the request's budget is spent."""
        if self.tool_calls_spent >= self.max_tool_calls:
            return False
        self.tool_calls_spent += 1
        return True


def _optional_ascii_id(value: str | None) -> tuple[str | None, bool]:
    """(normalized value, ok). An empty string means "not given" (the model sometimes sends it)."""
    if value is None or value.strip() == "":
        return None, True
    value = value.strip()
    return value, ASCII_ID_PATTERN.fullmatch(value) is not None


def _log_tool(name: str, started: float, outcome: str, **fields: Any) -> None:
    duration_ms = round((time.perf_counter() - started) * 1000, 1)
    _log.info(
        "tool call",
        extra={"fields": {"tool": name, "outcome": outcome, "duration_ms": duration_ms, **fields}},
    )


_BUDGET_SPENT = "tool call budget spent for this question: answer with the data you already have"


@tool
async def get_fleet_live_state(
    runtime: ToolRuntime[AssistantContext], site_id: str | None = None
) -> str:
    """Latest live state of every registered robot, with a summary.

    Returns each robot's connectivity, operational_status (IDLE, MOVING, EXECUTING_MISSION,
    CHARGING, ERROR, EMERGENCY_STOPPED, MAINTENANCE), pose (x_m, y_m, yaw_rad in the map frame),
    battery_percentage, charging, temperature_c, mission_id, mission_progress_percent and
    last_seen_at (simulated time). The summary gives counts per status and connectivity, the
    lowest battery and the highest temperature. Use it for fleet-wide questions.

    Args:
        site_id: Optional site filter, e.g. "warehouse-1". Leave empty for every site.
    """
    name = "get_fleet_live_state"
    started = time.perf_counter()
    source = "GET /api/v1/robots/live"
    context = runtime.context
    context.record(name)
    site, ok = _optional_ascii_id(site_id)
    if not ok:
        _log_tool(name, started, "invalid_argument")
        return render_tool_error(source, "invalid site_id format")
    if not context.take_budget():
        _log_tool(name, started, "budget_spent")
        return render_tool_error(source, _BUDGET_SPENT)
    try:
        body = await context.backend.fleet_live(
            token=context.token, correlation_id=context.correlation_id, site_id=site
        )
    except BackendRejectedError:
        _log_tool(name, started, "rejected")
        return render_tool_error(source, "the backend rejected the parameters")
    items, dropped = sanitize_items(body.get("items"), sanitize_live_state)
    generated_at = body.get("generated_at")
    # Untrusted like every other field: a value that is not an RFC 3339 timestamp is dropped.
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
    _log_tool(name, started, "ok", robots=len(items))
    return render_tool_data(source, data, list_key="robots")


@tool
async def get_robot_live_state(runtime: ToolRuntime[AssistantContext], robot_id: str) -> str:
    """Latest live state of one robot: connectivity, operational_status, pose (x_m, y_m, yaw_rad,
    map frame), battery_percentage, charging, temperature_c, mission, last_seen_at (simulated
    time).

    Args:
        robot_id: The robot id, e.g. "rbt-sim-amr-0003" (lower case, starts with "rbt-").
    """
    name = "get_robot_live_state"
    started = time.perf_counter()
    context = runtime.context
    context.record(name)
    candidate = robot_id.strip().lower()
    if ROBOT_ID_PATTERN.fullmatch(candidate) is None:
        _log_tool(name, started, "invalid_argument")
        return render_tool_error(
            "GET /api/v1/robots/{robot_id}/live",
            "invalid robot_id format: expected an id like rbt-sim-amr-0003",
        )
    source = f"GET /api/v1/robots/{candidate}/live"
    if not context.take_budget():
        _log_tool(name, started, "budget_spent")
        return render_tool_error(source, _BUDGET_SPENT)
    try:
        body = await context.backend.robot_live(
            token=context.token, correlation_id=context.correlation_id, robot_id=candidate
        )
    except BackendRejectedError:
        _log_tool(name, started, "rejected", robot_id=candidate)
        return render_tool_error(source, "the backend rejected the robot_id")
    if body is None:
        _log_tool(name, started, "not_found", robot_id=candidate)
        return render_tool_error(source, f"robot not found: no registered robot {candidate}")
    clean = sanitize_live_state(body)
    if clean is None:
        _log_tool(name, started, "invalid_data", robot_id=candidate)
        return render_tool_error(source, "the backend returned invalid data for this robot")
    _log_tool(name, started, "ok", robot_id=candidate)
    return render_tool_data(source, {"robot": clean})


@tool
async def list_registered_robots(
    runtime: ToolRuntime[AssistantContext], site_id: str | None = None, model: str | None = None
) -> str:
    """Registered robots from the fleet registry: robot_id, serial_number, model, site_id,
    capabilities, firmware and software versions, lifecycle_state (ACTIVE, MAINTENANCE,
    DECOMMISSIONED) and registered_at. No live data: use get_fleet_live_state for that.

    Args:
        site_id: Optional site filter, e.g. "warehouse-1".
        model: Optional robot model filter, e.g. "sim-amr-v1".
    """
    name = "list_registered_robots"
    started = time.perf_counter()
    source = "GET /api/v1/robots"
    context = runtime.context
    context.record(name)
    site, site_ok = _optional_ascii_id(site_id)
    robot_model, model_ok = _optional_ascii_id(model)
    if not (site_ok and model_ok):
        _log_tool(name, started, "invalid_argument")
        return render_tool_error(source, "invalid site_id or model format")
    if not context.take_budget():
        _log_tool(name, started, "budget_spent")
        return render_tool_error(source, _BUDGET_SPENT)
    raw_items: list[Any] = []
    cursor: str | None = None
    more_pages = False
    try:
        for _ in range(MAX_ROBOT_PAGES):
            page = await context.backend.robots_page(
                token=context.token,
                correlation_id=context.correlation_id,
                site_id=site,
                model=robot_model,
                cursor=cursor,
                limit=ROBOTS_PAGE_LIMIT,
            )
            page_items = page.get("items")
            if isinstance(page_items, list):
                raw_items.extend(page_items)
            next_cursor = page.get("next_cursor")
            if not isinstance(next_cursor, str) or not next_cursor:
                more_pages = False
                break
            cursor = next_cursor
            more_pages = True
    except BackendRejectedError:
        _log_tool(name, started, "rejected")
        return render_tool_error(source, "the backend rejected the parameters")
    items, dropped = sanitize_items(raw_items, sanitize_robot)
    data: dict[str, Any] = {"robots": items, "robots_total": len(items)}
    if more_pages:
        data["more_robots_not_listed"] = True
    if dropped:
        data["robots_dropped_invalid_id"] = dropped
    _log_tool(name, started, "ok", robots=len(items))
    return render_tool_data(source, data, list_key="robots")


TOOLS = [get_fleet_live_state, get_robot_live_state, list_registered_robots]
# What the model may call. Every tool is a GET: none can change state.
TOOL_NAMES = frozenset(t.name for t in TOOLS)

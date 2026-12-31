"""Tool: the registered robots (model, site, versions...), as opposed to their live state.

Strands concept: a `@tool(context=True)` function, like `live_state_tools.py`.

It reads 50 robots per page and at most 4 pages, so one question cannot read a huge registry.
"""

from typing import Any

from strands import ToolContext, tool

from ...fleet_request import FleetRequest, fleet_request_from
from ...state.update_state import set_current_site
from ..check_arguments import checked_optional_id
from ..mark_as_data import render_tool_data
from .clean_backend_records import sanitize_items, sanitize_robot

ROBOTS_PAGE_LIMIT = 50
MAX_ROBOT_PAGES = 4
REGISTRY_SOURCE = "GET /api/v1/robots"


async def read_robot_pages(
    request: FleetRequest, site_id: str | None, model: str | None
) -> tuple[list[Any], bool]:
    """The robots of the first pages, and True when the registry holds more of them."""
    robots: list[Any] = []
    cursor: str | None = None
    for _ in range(MAX_ROBOT_PAGES):
        page = await request.robots_page(
            site_id=site_id, model=model, cursor=cursor, limit=ROBOTS_PAGE_LIMIT
        )
        items = page.get("items")
        if isinstance(items, list):
            robots.extend(items)
        cursor = page.get("next_cursor")
        if not isinstance(cursor, str) or not cursor:
            return robots, False
    return robots, True


@tool(context=True)
async def list_registered_robots(
    tool_context: ToolContext, site_id: str | None = None, model: str | None = None
) -> str:
    """Registered robots from the fleet registry: robot_id, serial_number, model, site_id,
    capabilities, firmware and software versions, lifecycle_state (ACTIVE, MAINTENANCE,
    DECOMMISSIONED) and registered_at. No live data: use get_fleet_live_state for that.

    Args:
        site_id: Optional site filter, e.g. "warehouse-1".
        model: Optional robot model filter, e.g. "sim-amr-v1".
    """
    request = fleet_request_from(tool_context.invocation_state)
    site_id = checked_optional_id(site_id, "site_id or model")
    model = checked_optional_id(model, "site_id or model")
    raw_robots, more_robots = await read_robot_pages(request, site_id, model)
    robots, dropped = sanitize_items(raw_robots, sanitize_robot)
    if robots:
        set_current_site(tool_context.agent, site_id)
    data: dict[str, Any] = {"robots": robots, "robots_total": len(robots)}
    if more_robots:
        data["more_robots_not_listed"] = True
    if dropped:
        data["robots_dropped_invalid_id"] = dropped
    return render_tool_data(REGISTRY_SOURCE, data, list_key="robots")

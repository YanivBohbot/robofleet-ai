"""Tool: the registered robots from the fleet registry (backend `GET /api/v1/robots`).

Static facts (model, site, capabilities, versions, lifecycle state), as opposed to the live
state of `fleet_live.py`. Same rules as every API tool: the caller's token, GET only,
allow-listed fields.

Strands concept: a `@tool(context=True)` function, like `fleet_live.py`.

- Follows the backend's cursor pagination, 50 robots per page and at most 4 pages (200 robots),
  so one question cannot page through a huge registry.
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
from .fleet_live import optional_ascii_id
from .records import sanitize_items, sanitize_robot

ROBOTS_PAGE_LIMIT = 50
MAX_ROBOT_PAGES = 4
REGISTRY_SOURCE = "GET /api/v1/robots"


@tool(context=True)
async def list_registered_robots(
    tool_context: ToolContext, site_id: str | None = None, model: str | None = None
) -> str | dict[str, Any]:
    """Registered robots from the fleet registry: robot_id, serial_number, model, site_id,
    capabilities, firmware and software versions, lifecycle_state (ACTIVE, MAINTENANCE,
    DECOMMISSIONED) and registered_at. No live data: use get_fleet_live_state for that.

    Args:
        site_id: Optional site filter, e.g. "warehouse-1".
        model: Optional robot model filter, e.g. "sim-amr-v1".
    """
    request = fleet_request_from(tool_context.invocation_state)
    site, site_ok = optional_ascii_id(site_id)
    robot_model, model_ok = optional_ascii_id(model)
    if not (site_ok and model_ok):
        return render_tool_error(REGISTRY_SOURCE, "invalid site_id or model format")
    raw_items: list[Any] = []
    cursor: str | None = None
    more_pages = False
    try:
        for _ in range(MAX_ROBOT_PAGES):
            page = await request.backend.robots_page(
                token=request.token,
                correlation_id=request.correlation_id,
                site_id=site,
                model=robot_model,
                cursor=cursor,
                limit=ROBOTS_PAGE_LIMIT,
            )
            page_items = page.get("items")
            if isinstance(page_items, list):
                raw_items.extend(page_items)
            next_cursor = page.get("next_cursor")
            more_pages = isinstance(next_cursor, str) and bool(next_cursor)
            if not more_pages:
                break
            cursor = next_cursor
    except BackendRejectedError:
        return render_tool_error(REGISTRY_SOURCE, "the backend rejected the parameters")
    except BackendForbiddenError:
        return forbidden_tool_error(REGISTRY_SOURCE)
    except (BackendAuthError, BackendUnavailableError) as error:
        return stop_for_backend_failure(request, tool_context, error, REGISTRY_SOURCE)
    items, dropped = sanitize_items(raw_items, sanitize_robot)
    data: dict[str, Any] = {"robots": items, "robots_total": len(items)}
    if more_pages:
        data["more_robots_not_listed"] = True
    if dropped:
        data["robots_dropped_invalid_id"] = dropped
    return render_tool_data(REGISTRY_SOURCE, data, list_key="robots")

"""Access check shared by the SQL and Kafka tools: may the CALLER see this robot at all?

Those tools read stores the backend does not guard, so before reading they ask the backend
`GET /api/v1/robots/{robot_id}` with the caller's own token. The backend stays the only authority
(ADR-0011): a future per-site rule there applies here with no change.

Strands concept: none of its own; it reads the token from the tool's `ToolContext` and, on 401 or
an outage, cancels the run through `backend_failure.py`.

- Fails closed: 404 "robot not found", 403 "forbidden", nothing read and the run goes on; 401 or
  backend down: the whole request stops (`stop_for_backend_failure`: 401 or 503).
- The MongoDB MCP tools have no such check: an accepted residual while every role may read every
  robot and the notes are fictional (ADR-0019, M1).
"""

from typing import Any

from strands import ToolContext

from ...context.request_context import FleetRequest
from ...context.tool_data import render_tool_error
from .backend_client import (
    BackendAuthError,
    BackendForbiddenError,
    BackendRejectedError,
    BackendUnavailableError,
)
from .backend_failure import forbidden_tool_error, stop_for_backend_failure


async def robot_access_error(
    request: FleetRequest, tool_context: ToolContext, robot_id: str, source: str
) -> dict[str, Any] | None:
    """None when the caller may see `robot_id` (already validated); else the tool's answer."""
    try:
        robot = await request.backend.robot(
            token=request.token, correlation_id=request.correlation_id, robot_id=robot_id
        )
    except BackendForbiddenError:
        return forbidden_tool_error(source)
    except BackendRejectedError:
        return render_tool_error(source, "the backend rejected the robot_id")
    except (BackendAuthError, BackendUnavailableError) as error:
        return stop_for_backend_failure(request, tool_context, error, source)
    if robot is None:
        return render_tool_error(source, f"robot not found: no registered robot {robot_id}")
    return None

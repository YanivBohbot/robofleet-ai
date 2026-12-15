"""What an API tool does when the backend refuses the token or is down: stop the whole agent.

Role in the architecture: keeps the old HTTP contract. Strands turns any exception raised in a
tool into an error result for the model (strands 1.69.0, `strands/tools/decorator.py`
DecoratedFunctionTool.stream), so raising would let the model answer "no data" for an outage.
Instead the tool records the failure on the per-request context and calls
`tool_context.agent.cancel()` (strands `Agent.cancel`): the run ends with
`stop_reason="cancelled"`, and the chat pipeline answers 401 (token refused) or 503 (backend
down) itself. The model is told only that the backend is unavailable.

A 403 (`BackendForbiddenError`) is NOT such a failure: the token is valid, its role just may not
read that resource. The tool answers "forbidden" to the model (`forbidden_tool_error`) and the run
goes on; it never lands in `FleetRequest.failure`, so it can never turn into a 401 or a 503.
"""

from typing import Any

from strands import ToolContext

from ...context.request_context import FleetRequest
from ...context.tool_data import render_tool_error
from .backend_client import BackendAuthError, BackendUnavailableError

FORBIDDEN_MESSAGE = "forbidden: the caller's role may not read this data"


def stop_for_backend_failure(
    request: FleetRequest,
    tool_context: ToolContext,
    error: BackendAuthError | BackendUnavailableError,
    source: str,
) -> dict[str, Any]:
    request.failure = error
    tool_context.agent.cancel()
    return render_tool_error(source, "the fleet backend is unavailable")


def forbidden_tool_error(source: str) -> dict[str, Any]:
    return render_tool_error(source, FORBIDDEN_MESSAGE)

"""What an API tool does when the backend refuses the token or is down: stop the whole agent.

Raising in a tool would let the model answer "no data" for an outage. Instead the tool records
the failure on the per-request context and cancels the run, and the chat pipeline answers 401
(token refused) or 503 (backend down) itself. The model is told only that the backend is down.

Strands concept: cancelling a run from a tool. Strands turns any exception raised in a tool into
an error result for the model (strands 1.70.0, `strands/tools/decorator.py`); calling
`tool_context.agent.cancel()` instead ends the run with `stop_reason="cancelled"`.

- A 403 (`BackendForbiddenError`) is NOT such a failure: the token is valid, its role just may
  not read that resource. The tool answers "forbidden" and the run goes on.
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

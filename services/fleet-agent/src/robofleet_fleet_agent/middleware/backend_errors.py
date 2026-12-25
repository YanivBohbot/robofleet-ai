"""Middleware: what a failed call of one of OUR tools becomes, in one place.

Tools let a `BackendError` raise; Strands turns it into an error result that carries it. This
handler maps it: 400 / 403 are data for the model, a 401 or an outage stops the run (the API
answers 401 or 503), anything else is a fixed text, never the exception's own.

Strands concept: middleware. A Wrap handler on `ExecuteToolStage` surrounds one tool call; it may
call `next_fn` again or yield another `ToolResultEvent` (strands 1.70.0, `strands/middleware/`).
Why not a hook: `AfterToolCallEvent` can also change a result or ask for a retry, but that retry
fires the Before and After hooks again (two audit lines, two budget units). Middleware retries
inside one pair of hooks.

- A `BackendTransientError` is retried ONCE, for the read-only tools only: `propose_maintenance`
  marks its one proposal before it asks the backend, so a second attempt would refuse itself.
- `FleetAnswer` (the model needs its validation errors) and the MCP tools (never a
  `BackendError`; `hooks/mcp_result_wrapper.py` wraps their errors) pass through untouched.
- Never `try/except` around `next_fn`: it would swallow the interrupt of a proposal.
"""

import asyncio
from collections.abc import AsyncGenerator
from typing import cast

from pydantic import ValidationError
from strands import Agent
from strands.middleware import ExecuteToolContext, MiddlewareNext, ToolResultEvent, TypedEvent

from ..config.json_logs import get_logger
from ..context.request_context import fleet_request_from
from ..context.tool_data import render_tool_error
from ..tools.backend.backend_client import (
    BackendAuthError,
    BackendForbiddenError,
    BackendRejectedError,
    BackendTransientError,
    BackendUnavailableError,
)

_log = get_logger("middleware")

RETRY_PAUSE_S = 0.2  # enough for a dropped connection; a real outage must fail fast

# Fixed texts for the model.
FORBIDDEN = "forbidden: the caller's role may not read this data"
REJECTED = "the backend rejected the parameters"
UNAVAILABLE = "the fleet backend is unavailable"
INVALID_ARGUMENTS = "invalid arguments: check them against this tool's input schema"
TOOL_FAILED = "the tool failed: answer without this data"


class BackendErrorMiddleware:
    """`own`: the tools whose errors are mapped; `retryable`: those that may run twice."""

    def __init__(self, own: frozenset[str], retryable: frozenset[str]) -> None:
        self._own = own
        self._retryable = retryable

    async def __call__(
        self, context: ExecuteToolContext, next_fn: MiddlewareNext[ExecuteToolContext, TypedEvent]
    ) -> AsyncGenerator[TypedEvent, None]:
        if context.tool_use["name"] not in self._own:
            async for event in next_fn(context):
                yield event
            return
        for first_attempt in (True, False):
            result: ToolResultEvent | None = None
            async for event in next_fn(context):
                if isinstance(event, ToolResultEvent):
                    result = event  # held back: only the last attempt's result may leave
                else:
                    yield event
            if result is None:
                return  # the tool raised an interrupt: forwarded above, there is no result
            if first_attempt and await self._pause_then_may_retry(context, result.exception):
                continue
            yield _mapped(context, result)
            return

    async def _pause_then_may_retry(
        self, context: ExecuteToolContext, error: Exception | None
    ) -> bool:
        """Wait before the second attempt; False (without a wait when known) if there is none."""
        name = context.tool_use["name"]
        if not isinstance(error, BackendTransientError) or name not in self._retryable:
            return False
        # Cancelled: a deadline, a disconnect, or another tool's failure, now or during the pause.
        if context.cancel_signal.is_set():
            return False
        await asyncio.sleep(RETRY_PAUSE_S)
        if context.cancel_signal.is_set():
            return False
        fields = {
            "correlation_id": fleet_request_from(context.invocation_state).correlation_id,
            "tool": name,
            "error_class": type(error).__name__,
        }
        _log.warning("tool retried", extra={"fields": fields})
        return True


def _mapped(context: ExecuteToolContext, result: ToolResultEvent) -> ToolResultEvent:
    """The result the model gets: unchanged without an exception, else a fixed text."""
    error = result.exception
    if error is None:
        return result
    if isinstance(error, BackendForbiddenError):
        message = FORBIDDEN
    elif isinstance(error, BackendRejectedError):
        message = REJECTED
    elif isinstance(error, (BackendAuthError, BackendUnavailableError)):
        _stop_run(context, error)
        message = UNAVAILABLE
    elif isinstance(error.__cause__, ValidationError):
        # `@tool` refused the model's arguments (strands 1.70.0, `strands/tools/decorator.py`
        # `validate_input`): its text would quote them back.
        message = INVALID_ARGUMENTS
    else:
        message = TOOL_FAILED
    rendered = render_tool_error(context.tool_use["name"], message)
    return ToolResultEvent(
        {
            "toolUseId": context.tool_use["toolUseId"],
            "status": "error",
            "content": rendered["content"],
        },
        exception=error,  # the audit log reads its class
    )


def _stop_run(
    context: ExecuteToolContext, error: BackendAuthError | BackendUnavailableError
) -> None:
    """Record the failure for the API (401 / 503) and cancel the run: no made-up answer."""
    request = fleet_request_from(context.invocation_state)
    # Tools of one turn run in parallel: an outage must not hide a token another one saw refused.
    if not isinstance(request.failure, BackendAuthError):
        request.failure = error
    cast(Agent, context.agent).cancel()

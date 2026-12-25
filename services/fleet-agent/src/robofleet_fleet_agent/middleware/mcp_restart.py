"""Middleware: when an MCP tool call fails because its server died, restart it and call again.

The MongoDB MCP server is a child process. If it exits, every later call fails at once. This
handler asks `tools/mcp/server.py` `McpServer.recover()` what the failure means, then keeps the
error (a bad query), calls once more (the server was restarted), or answers a fixed text.

Strands concept: a second Wrap handler on `ExecuteToolStage`, next to `backend_errors.py`. Each
one handles its own tool names and passes the others through, so their order does not matter.
The Before and After hooks still run once per call (strands 1.70.0, `strands/middleware/`).

- An argument that cannot be encoded as UTF-8 (a lone surrogate) is refused before the call: the
  MCP SDK would close the session, for every user, on trying to send it.
- Calling twice is safe because every MCP tool we allow is read-only (ADR-0019).
- A dead server gives an error result; a client stopped after a failed restart raises, which
  Strands turns into a result with an `exception`. Both arrive here as a `ToolResultEvent`.
- The fixed text is plain: `hooks/mcp_result_wrapper.py` wraps it as `<tool_data>` afterwards.
"""

import json
from collections.abc import AsyncGenerator
from typing import Any, cast

from strands.middleware import ExecuteToolContext, MiddlewareNext, ToolResultEvent, TypedEvent

from ..context.request_context import fleet_request_from
from ..tools.mcp.server import Recovery
from .backend_errors import INVALID_ARGUMENTS

SOURCE_DOWN = "this data source is unavailable for now: answer without it and say so"


class McpRestartMiddleware:
    """`mcp_tool_names`: the MCP tools listed at startup; other tools are left alone."""

    def __init__(self, mcp_tool_names: frozenset[str]) -> None:
        self._names = mcp_tool_names

    async def __call__(
        self, context: ExecuteToolContext, next_fn: MiddlewareNext[ExecuteToolContext, TypedEvent]
    ) -> AsyncGenerator[TypedEvent, None]:
        ours = context.tool_use["name"] in self._names
        if ours and not _can_be_sent(context.tool_use["input"]):
            yield _fixed_error(context, INVALID_ARGUMENTS)
            return
        server = fleet_request_from(context.invocation_state).mcp_server if ours else None
        if server is None:
            async for event in next_fn(context):
                yield event
            return
        for first_attempt in (True, False):
            seen_restarts = server.restarts  # read before the call: see `McpServer.recover`
            result: ToolResultEvent | None = None
            async for event in next_fn(context):
                if isinstance(event, ToolResultEvent):
                    result = event  # held back: only the last attempt's result may leave
                else:
                    yield event
            if result is None:
                return
            if _server_answered(result):
                yield result
                return
            recovery = await server.recover(seen_restarts, context.cancel_signal)
            if recovery is Recovery.HEALTHY:
                yield result
                return
            retry = recovery is Recovery.RESTARTED and first_attempt
            if not retry or context.cancel_signal.is_set():
                yield _fixed_error(context, SOURCE_DOWN, result.exception)
                return


def _server_answered(event: ToolResultEvent) -> bool:
    """True when the result says nothing about the server's health.

    A success, an error the server itself reported (`isError`), or a call our own cancel signal
    ended (`cancelled`): the keys of `MCPToolResult` (strands 1.70.0, `tools/mcp/mcp_types.py`)."""
    result = cast(dict[str, Any], event.tool_result)
    return result["status"] == "success" or bool(result.get("isError") or result.get("cancelled"))


def _can_be_sent(arguments: Any) -> bool:
    """False when a string, at any depth, keys included, has no UTF-8 form."""
    try:
        json.dumps(arguments, ensure_ascii=False).encode()
    except UnicodeEncodeError:
        return False
    return True


def _fixed_error(
    context: ExecuteToolContext, message: str, error: Exception | None = None
) -> ToolResultEvent:
    """A fixed text for the model, never the connection's own; the audit log reads `error`."""
    return ToolResultEvent(
        {
            "toolUseId": context.tool_use["toolUseId"],
            "status": "error",
            "content": [{"text": message}],
        },
        exception=error,
    )

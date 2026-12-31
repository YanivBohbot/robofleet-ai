"""Middleware: when an MCP tool call fails because its server died, restart it and call again.

The MongoDB MCP server is a child process. `McpServer.recover()`
(`agent/tools/incident_notes/mcp_server.py`) says what the failure means; this handler keeps the
error (a bad query), calls once more (the server was restarted), or answers a fixed text. Calling
twice is safe: these tools only read.

Strands concept: a second handler on `ExecuteToolStage`, next to `failed_tool_calls.py`. Each one
handles its own tool names and lets the others through, so their order does not matter.

A dead server gives an error result; a client stopped after a failed restart raises, which Strands
turns into a result with an `exception`. Both arrive here as a `ToolResultEvent`.
"""

from collections.abc import AsyncGenerator
from typing import Any, cast

from strands.middleware import ExecuteToolContext, MiddlewareNext, ToolResultEvent, TypedEvent

from ..fleet_request import fleet_request_from
from ..tools.data_sources import Recovery

SOURCE_DOWN = "this data source is unavailable for now: answer without it and say so"


class McpRestartMiddleware:
    """`mcp_tool_names`: the MCP tools listed at startup; other tools are left alone."""

    def __init__(self, mcp_tool_names: frozenset[str]) -> None:
        self._names = mcp_tool_names

    async def __call__(
        self, context: ExecuteToolContext, next_fn: MiddlewareNext[ExecuteToolContext, TypedEvent]
    ) -> AsyncGenerator[TypedEvent, None]:
        ours = context.tool_use["name"] in self._names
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

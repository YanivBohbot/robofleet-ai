"""The stdio transport of an MCP server, with the one thing Strands lacks: a way to abort it.

`MCPClient` calls `connect()` on each start. It runs the server as a child process (its stderr goes
to the null device, closed again with the process) and yields the MCP SDK's streams.

Strands concept: a transport is a callable that returns an async context manager; `MCPClient`
enters it in its background thread and keeps it open for the whole session (strands 1.70.0,
`strands/tools/mcp/mcp_client.py` `_async_background_thread`).

- Why `abort()`: `startup_timeout` does not end a start. When it expires, `start()` waits for a
  thread that still waits for the server's first answer. A server that starts but stays silent
  would block it forever, and `stop()` too (they share a lock). Checked on 2026-12-25.
- `abort()` cancels the transport's own scope: the MCP SDK then kills the child process (its
  cleanup is shielded, mcp 2.3.0 `mcp/client/stdio.py`), and `start()` raises.
"""

import asyncio
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from typing import Any

import anyio
from mcp import StdioServerParameters, stdio_client


class StdioTransport:
    def __init__(self, parameters: StdioServerParameters) -> None:
        self._parameters = parameters
        self._opened: tuple[asyncio.AbstractEventLoop, anyio.CancelScope] | None = None

    @asynccontextmanager
    async def connect(self) -> AsyncGenerator[Any]:
        """Start the child process, yield its streams, end the process on the way out."""
        with anyio.CancelScope() as scope:
            self._opened = (asyncio.get_running_loop(), scope)
            try:
                with open(os.devnull, "w") as errlog:  # noqa: ASYNC230 - the null device
                    async with stdio_client(self._parameters, errlog=errlog) as streams:
                        yield streams
            finally:
                self._opened = None
        if scope.cancelled_caught:
            raise ConnectionError("the MCP transport was aborted")

    def abort(self) -> None:
        """End the process and the session. From any thread, repeatable, harmless when closed."""
        if (opened := self._opened) is None:
            return
        loop, scope = opened
        with suppress(RuntimeError):  # the loop was closed in between
            loop.call_soon_threadsafe(scope.cancel)

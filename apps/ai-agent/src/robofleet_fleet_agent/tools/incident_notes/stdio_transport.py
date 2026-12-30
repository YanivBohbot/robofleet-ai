"""How we talk to the MCP server, a child process, with the one thing Strands lacks: `abort()`.

Strands concept: a transport is a callable that returns an async context manager. `MCPClient` enters
it in its own thread at each start, and keeps it open until the stop.

Why `abort()`: in strands 1.70.0, `startup_timeout` does not end a start. A server that starts but
stays silent blocks `start()` for ever, and `stop()` too (they share a lock). `abort()` cancels the
transport from inside: the MCP SDK then ends the child process, and `start()` raises.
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

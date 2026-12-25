"""The life of one MCP server process: start, health check, restart, stop. One per app.

`api/app.py` starts and stops it; `middleware/mcp_restart.py` calls `recover()` when a tool call
failed. The rules and their reasons: ARCHITECTURE.md 4.12.

Strands concept: the manual lifecycle of `MCPClient`. `start()`, `list_tools_sync()` and `stop()`
block, so they run in this class's own threads. After a stop, the SAME client can start again and
the `MCPAgentTool`s listed at boot still work (strands 1.70.0, `strands/tools/mcp/mcp_client.py`).
Its `auto_reconnect` option does not cover a stdio server that exits (same file, docstring).

- One shared task checks and restarts. Every failed call waits for it without owning it, so a
  cancelled request neither stops the restart nor releases the others.
- `restarts` counts the successful ones. A call that failed under an older count only has to run
  again: someone else already repaired the server.
- Everything is bounded: see the constants below.
- After `stop()`, nothing starts any more, and a start in progress is aborted.
"""

import asyncio
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from typing import Any

from strands.tools.mcp import MCPAgentTool, MCPClient

from ...config.json_logs import get_logger

_log = get_logger("mcp")

RECOVERY_WAIT_S = 10.0  # then the calls get an answer; a request must not hold its slot longer
START_TIMEOUT_S = 15.0  # a normal start takes about 2 s
ANSWER_TIMEOUT_S = 5.0  # for `tools/list`, which the server answers from memory
RESTART_DELAY_S = 30.0  # from the end of one restart, failed or not, to the next one
POLL_S = 0.05  # how often a wait looks at its `threading.Event`, or repeats an abort


class Recovery(Enum):
    """What `recover()` found, hence what to do with the failed call."""

    HEALTHY = "healthy"  # the server answers: the error is about the call itself
    RESTARTED = "restarted"  # a new process runs: call again
    DOWN = "down"  # no server for now


class McpServer:
    """`abort` ends a start that hangs (`StdioTransport.abort`)."""

    def __init__(
        self,
        client: MCPClient,
        abort: Callable[[], None],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.client = client
        self.restarts = 0
        self._abort = abort
        self._clock = clock
        self._closed = False
        self._next_restart_at = float("-inf")
        self._recovery: asyncio.Task[Recovery] | None = None
        self._give_up_at = 0.0  # when the calls stop waiting for `_recovery`
        # Not asyncio's default pool: long Bedrock calls can fill it, and a health check that
        # queues behind them would condemn a healthy server. Two: a step of the lifecycle must
        # not wait for a listing that hangs.
        self._threads = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mcp")

    async def start(self) -> tuple[MCPAgentTool, ...]:
        """Open the session and list its tools; on any failure, log, stop and return no tools."""
        try:
            await self._start_client()
            tools = await self._list_tools()
        except Exception as error:
            failure = {"error_class": type(error).__name__}
            _log.warning("mcp server not started", extra={"fields": failure})
            await self._stop_client()
            return ()
        _log.info("mcp server started", extra={"fields": {"tools": [t.tool_name for t in tools]}})
        return tools

    async def recover(self, seen_restarts: int, cancel_signal: threading.Event) -> Recovery:
        """After a failed call: is the server alive, and if not, restart it (once for everyone).

        `seen_restarts`: the value of `restarts` when that call began."""
        if self._closed:
            return Recovery.DOWN
        if self.restarts != seen_restarts:
            return Recovery.RESTARTED
        # No `await` between this test and the assignment: two calls cannot both create a task.
        if self._recovery is None or self._recovery.done():
            self._recovery = asyncio.create_task(self._check_then_restart())
            self._give_up_at = time.monotonic() + RECOVERY_WAIT_S
        recovery = self._recovery
        while not recovery.done():
            if cancel_signal.is_set() or time.monotonic() > self._give_up_at:
                return Recovery.DOWN  # this call gives up; the shared task goes on
            await asyncio.wait({recovery}, timeout=POLL_S)  # never cancels `recovery`
        return recovery.result()

    async def stop(self) -> None:
        """Close for good: end a restart in progress, then the session and its process."""
        self._closed = True
        while self._recovery is not None and not self._recovery.done():
            self._abort()  # repeated: a start may not have opened its transport yet
            await asyncio.wait({self._recovery}, timeout=POLL_S)
        error = await self._stop_client()
        if error is not None:
            failure = {"error_class": type(error).__name__}
            _log.warning("mcp server stop failed", extra={"fields": failure})
        self._threads.shutdown(wait=False)

    async def _check_then_restart(self) -> Recovery:
        """The shared task. Never raises: its result is read by every waiting call."""
        try:
            await self._list_tools()
            return Recovery.HEALTHY
        except Exception:  # noqa: S110 - any failure means the same: it does not answer
            pass
        if self._closed or self._clock() < self._next_restart_at:
            return Recovery.DOWN
        started = time.perf_counter()
        error_class = None
        try:
            await self._stop_client()  # a dead session may close with an error: expected here
            await self._start_client()
            self.restarts += 1
        except Exception as error:
            error_class = type(error).__name__
            await self._stop_client()
        self._next_restart_at = self._clock() + RESTART_DELAY_S
        _log.warning(
            "mcp server restart",
            extra={
                "fields": {
                    "outcome": "ok" if error_class is None else "failed",
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    "error_class": error_class,
                }
            },
        )
        return Recovery.RESTARTED if error_class is None else Recovery.DOWN

    async def _start_client(self) -> None:
        """`client.start()`, aborted when it takes too long or when its caller is cancelled."""
        if self._closed:
            raise ConnectionError("the MCP server is being stopped")
        starting = self._in_thread(self.client.start)
        try:
            await asyncio.wait({starting}, timeout=START_TIMEOUT_S)
        finally:
            if not starting.done():
                self._abort()
        await starting  # raises what `start` raised

    async def _list_tools(self) -> tuple[MCPAgentTool, ...]:
        """The tools the server offers; also the health check."""
        listing = self._in_thread(self.client.list_tools_sync)
        try:
            return tuple(await asyncio.wait_for(listing, ANSWER_TIMEOUT_S))
        except TimeoutError:
            self._abort()  # a hung server: closing its session frees the blocked thread
            raise

    async def _stop_client(self) -> Exception | None:
        """`client.stop()`; returns its error. The client is reset, ready to start, either way."""
        try:
            await self._in_thread(self.client.stop, None, None, None)
        except Exception as error:
            return error
        return None

    def _in_thread(self, function: Callable[..., Any], *args: Any) -> asyncio.Future[Any]:
        """Run a blocking client method. Unlike `asyncio.to_thread`, this does not copy the
        context: Strands' own thread must not keep the correlation id of one request."""
        return asyncio.get_running_loop().run_in_executor(self._threads, function, *args)

"""`POST /assistant/v1/chat/stream`: the chat route, with live tool progress as Server-Sent Events.

A second transport for the SAME pipeline: `app.py` `_serve` with `ChatPipeline.chat` runs
unchanged in one background task, and a queue joins it to the HTTP response. The first item
decides: a `Response` (401, 409, 429...) is sent as is; `OPENED` (the agent's first event)
starts a 200 `text/event-stream` with `tool` events, a `: ping` every 15 s and one `final`.

Strands concept: `Agent.stream_async` is an async iterator over the run's events, and a
caller-owned `cancel_signal` stops the run cooperatively at its next checkpoint (strands 1.70.0,
`strands/agent/agent.py`).

- A client that leaves only sets the cancel signal; the task is never `cancel()`ed, so the lock,
  the slot and the snapshot save run in their own `async with` / `finally` blocks.
- Why not FastAPI's native SSE, and the ASGI 2.3 / 2.4 disconnect detail: ARCHITECTURE.md 4.3.
"""

import asyncio
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Any

from fastapi import Request, Response
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from ...config.json_logs import get_logger
from ..contract.problems import problem_response
from ..contract.responses import Outcome
from ..contract.stream_events import PING, ToolEvent, ToolProgress, final_data, sse
from .chat_pipeline import ChatPipeline, PipelineStep

# A keep-alive with margin: the 30 s deadline already ends a run under a proxy's 60 s read
# timeout (NGF's default), and nothing is sent while the run waits for the user's lock or a slot
# (before the stream opens). The ping keeps idle intermediaries from closing a quiet stream.
PING_INTERVAL_S = 15.0
STREAM_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",  # nginx (NGF): do not buffer this response
}

DRAIN_TIMEOUT_S = 5.0  # at shutdown: how long the running streamed runs get to end

Serve = Callable[[PipelineStep], Awaitable[Response]]  # `app.py` `_serve` for this path
# `app.state.stream_tasks`: each running streamed run's task and its cancel signal.
StreamRuns = dict["asyncio.Task[None]", threading.Event]

_log = get_logger("api")


class _Opened:
    """The queue item that says: the agent started, the stream may open."""


OPENED = _Opened()
QueueItem = _Opened | ToolEvent | Response


class LiveRun:
    """One streamed run: the queue between the run's task and the response, and its signal."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[QueueItem] = asyncio.Queue()  # unbounded: a few items a run
        self.cancel = threading.Event()  # set when the client left; shared with the deadline
        self.correlation_id = ""
        self.final_sent = False
        self._progress = ToolProgress(frozenset())  # replaced by `allow` before the run
        self._opened = False

    async def step(
        self, pipeline: ChatPipeline, request: Request, correlation_id: str, outcome: Outcome
    ) -> Response:
        """The pipeline step `_serve` runs: `ChatPipeline.chat` with this run's two hooks."""
        self.correlation_id = correlation_id
        return await pipeline.chat(
            request,
            correlation_id,
            outcome,
            on_event=self.on_event,
            cancel_signal=self.cancel,
            on_tools=self.allow,
        )

    def allow(self, names: frozenset[str]) -> None:
        """The run's tool names (`pipeline/chat.py`): the only ones a `tool` event may show."""
        self._progress = ToolProgress(names)

    def on_event(self, event: Mapping[str, Any]) -> None:
        """Each event `stream_async` yields: open the stream once, queue the public events.

        Never raises: an error here would stop Strands' loop mid-run (`agents/run_agent.py`
        `_invoke`); progress is best effort, the `final` event still comes."""
        try:
            if not self._opened:
                self._opened = True
                self.queue.put_nowait(OPENED)
            for tool_event in self._progress.read(event):
                self.queue.put_nowait(tool_event)
        except Exception as error:
            _log.warning(
                "progress event dropped",
                extra={"fields": {"error_class": type(error).__name__}},
            )

    async def produce(self, serving: Awaitable[Response], instance: str) -> None:
        """The run's task: `_serve`, then its Response as the last queue item, always."""
        response: Response = problem_response(
            500, "Internal error.", instance=instance, correlation_id=self.correlation_id or None
        )
        try:
            response = await serving  # `_serve` turns every Exception into a Response
        finally:
            self.queue.put_nowait(response)  # also if the task itself was cancelled

    async def events(self) -> AsyncIterator[bytes]:
        """The response body: `tool` events and pings until the Response, then `final`."""
        while True:
            try:
                item = await asyncio.wait_for(self.queue.get(), PING_INTERVAL_S)
            except TimeoutError:
                yield PING
                continue
            if isinstance(item, Response):
                self.final_sent = True
                yield sse("final", final_data(item))
                return
            # OPENED is consumed by `stream_chat` (always the first item, put once); this check
            # only narrows the type for mypy.
            if not isinstance(item, _Opened):
                yield sse("tool", item)


class LiveStreamResponse(StreamingResponse):
    """The SSE response. If the client leaves before `final`, the run is cancelled."""

    def __init__(self, live: LiveRun, task: "asyncio.Task[None]") -> None:
        super().__init__(
            live.events(),
            media_type="text/event-stream",
            headers={**STREAM_HEADERS, "X-Correlation-Id": live.correlation_id},
        )
        self._live = live
        self._task = task

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        except ClientDisconnect:
            pass  # ASGI 2.4: a failed send; the client left, handled below like 2.3's disconnect
        finally:
            # Not the generator's `finally`: a body that never started would skip it.
            if not self._live.final_sent:
                self._live.cancel.set()  # the client left: Strands stops at its next checkpoint
            await asyncio.wait({self._task})  # the run releases the lock and the slot itself


async def stream_chat(request: Request, serve: Serve, *, instance: str) -> Response:
    """Start the run's task; answer with its first item (a Response, or the opened stream)."""
    live = LiveRun()
    task = asyncio.create_task(live.produce(serve(live.step), instance))
    runs: StreamRuns = request.app.state.stream_tasks
    runs[task] = live.cancel  # a strong reference until the run ends, on every branch below
    task.add_done_callback(lambda done: runs.pop(done, None))
    try:
        first = await live.queue.get()
    except BaseException:
        live.cancel.set()  # this route was cancelled before the stream opened
        raise
    if isinstance(first, Response):
        return first
    return LiveStreamResponse(live, task)


async def drain_streams(runs: StreamRuns, timeout_s: float = DRAIN_TIMEOUT_S) -> None:
    """At shutdown, before the clients close: ask every running streamed run to stop (its
    cancel signal, as a disconnect does) and wait a little for each to save and release."""
    for cancel in runs.values():
        cancel.set()
    if runs:
        await asyncio.wait(set(runs), timeout=timeout_s)

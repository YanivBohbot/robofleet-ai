"""`POST /assistant/v1/chat/stream`: the chat route, with live progress as Server-Sent Events.

Role in the architecture: a second transport for the SAME chat pipeline. The whole of
`app.py` `_serve(...)` with `ChatPipeline.chat` (every check, the error mapping, the request
log line, the token-cache discard) runs unchanged in ONE background task, the run's task; this
file only adds a queue between that task and the HTTP response:

    run's task:  _serve -> ChatPipeline.chat -> ... -> run_fleet_agent(on_event=...)
                   on_event: first Strands event -> OPENED, then each public `tool` event
                   at the end: the Response `/chat` would have sent
    the route:   waits for the FIRST item of the queue
                   a Response -> the stream never opened: sent as is (401, 413, 422, 429, 409,
                                 503, the pre-check refusal: the same as `/chat`)
                   OPENED     -> 200 `text/event-stream`: `tool` events, a `: ping` every 15 s,
                                 then `final` built from that Response (`contract/stream_events.py`)

The stream opens at the first event `Agent.stream_async` yields (strands 1.70.0
`strands/agent/agent.py`: `InitEventLoopEvent` comes first), so everything before it is still a
normal HTTP status: the per-user lock, the agent slot, the memory restore and the 409 of a
pending proposal (`agents/fleet_assistant.py` raises it before the run).

Strands concepts shown here: `Agent.stream_async` (an async iterator, the docs' path for
servers: strandsagents.com, "Async Iterators") and cooperative cancellation with a caller-owned
`cancel_signal` ("Use it when cancellation is driven from outside the agent - a client
disconnect", strands 1.70.0 `Agent.stream_async` docstring).

Cleanup on every exit path: the lock, the slot and the deadline live in ordinary `async with`
blocks INSIDE the run's task, so they are released however the run ends, even if the response
body is never iterated. The response only sets the cancel signal when the client left before
`final` (`LiveStreamResponse.__call__`, a `finally`), then waits for the task: Strands stops at
its next checkpoint, ends the invocation normally and saves the memory snapshot once. This file
never `cancel()`s the task, which could skip that save. One hard cancellation remains, the same
as on `/chat`: the outer `asyncio.timeout` of `ChatPipeline._guarded` (30 s) still cancels a run
whose model call ignores the cooperative signal for longer than `AGENT_DEADLINE_MARGIN_S`. The
LLM budget is a rate-limiter count taken in step 3g, as on `/chat`: nothing to give back. The task
is kept in `app.state.stream_tasks` until it ends (asyncio keeps only a weak reference to a task),
whichever branch the route took; at shutdown `drain_streams` cancels and awaits the ones left.

Disconnect detection depends on the ASGI HTTP spec version the server sends. uvicorn 0.58.0
reports "2.3" for HTTP (`uvicorn/protocols/http/h11_impl.py:218`,
`uvicorn/protocols/http/httptools_impl.py:236`): Starlette's `StreamingResponse` then listens for
`http.disconnect` while it streams. With "2.4" it only notices a failed `send`
(`ClientDisconnect`, caught in `LiveStreamResponse.__call__`). The tests cover both.

Why not FastAPI's native SSE (checked in fastapi 0.168.3, `fastapi/sse.py` `EventSourceResponse`
and `fastapi/routing.py`, the `is_sse_stream` branch): it streams a GENERATOR endpoint, so the
status (200) is fixed before the first item and a 401, 409 or 429 found by the pipeline could
only be sent as an event, not as the JSON route's HTTP answer; it runs the generator in an anyio
task group that is cancelled at teardown, the hard cancellation this route avoids; and it sends
`Cache-Control: no-cache` without `no-transform`. Its ping is the same `: ping` every 15 s.

Contents:
- `PING_INTERVAL_S`, `STREAM_HEADERS`: the keep-alive period and the anti-buffering headers.
- `LiveRun`: one streamed run: its queue, its cancel signal, the pipeline step it runs, and the
  tool names its `tool` events may show (the run's own, `agents/fleet_assistant.py`
  `run_tool_names`: nothing is shown before they are known).
- `LiveStreamResponse`: the SSE response; sets the cancel signal if the client left early.
- `stream_chat`: the route: start the run's task, answer with its first item.
- `drain_streams`: at shutdown, cancel the running streamed runs and wait a little for them.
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
from .steps import ChatPipeline, PipelineStep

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

        Never raises: an error here would stop Strands' loop mid-run (`agents/fleet_assistant.py`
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

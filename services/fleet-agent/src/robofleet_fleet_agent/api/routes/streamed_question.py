"""`POST /assistant/v1/chat/stream`: a question, with live tool progress as Server-Sent Events.

The question itself is `routes/question.py`, unchanged, run in one background task. A queue
(`routes/live_run.py`) joins it to the HTTP response, and its first item decides: a `Response`
(401, 409, 429...) is sent as is; `OPENED` (the agent's first event) starts a 200
`text/event-stream` with `tool` events, a `: ping` every 15 s and one `final`.

- A client that leaves only sets the cancel signal; the task is never `cancel()`ed, so the lock,
  the slot and the snapshot save run in their own `async with` / `finally` blocks.
- Why not FastAPI's native SSE, and the ASGI 2.3 / 2.4 disconnect detail: ARCHITECTURE.md 4.3.
"""

import asyncio
import threading
from collections.abc import AsyncIterator, Awaitable

from fastapi import Request, Response
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from ...monitoring.request_log import RequestLog
from ..contract.problems import problem_response
from ..contract.stream_events import PING, final_data, sse
from .live_run import LiveRun, Opened
from .question import answer_question
from .shared_steps import respond_and_log

# A keep-alive with margin: the 30 s deadline already ends a run under a proxy's 60 s read
# timeout (NGF's default), and nothing is sent while the run waits for the user's lock or a slot
# (before the stream opens). The ping keeps idle intermediaries from closing a quiet stream.
PING_INTERVAL_S = 15.0
STREAM_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",  # nginx (NGF): do not buffer this response
}

DRAIN_TIMEOUT_S = 5.0  # at shutdown: how long the running streams get to end

# `app.state.stream_tasks`: the task of each running stream and its cancel signal.
StreamTasks = dict["asyncio.Task[None]", threading.Event]


async def stream_question(request: Request, log: RequestLog) -> Response:
    """Start the run's task; answer with its first item (a Response, or the opened stream)."""
    live = LiveRun()
    question = respond_and_log(log, answer_question(request, log, live))
    task = asyncio.create_task(_run_to_the_end(question, live, log))
    running: StreamTasks = request.app.state.stream_tasks
    running[task] = live.cancel  # a strong reference until the run ends, on every branch below
    task.add_done_callback(lambda done: running.pop(done, None))
    try:
        first = await live.queue.get()
    except BaseException:
        live.cancel.set()  # this route was cancelled before the stream opened
        raise
    if isinstance(first, Response):
        return first
    return LiveStreamResponse(live, task, log.correlation_id)


async def _run_to_the_end(question: Awaitable[Response], live: LiveRun, log: RequestLog) -> None:
    """The task: the question's Response is the last queue item, always."""
    response: Response = problem_response(
        500, "Internal error.", instance=log.path, correlation_id=log.correlation_id
    )
    try:
        response = await question  # `respond_and_log` turns every Exception into a Response
    finally:
        live.queue.put_nowait(response)  # also if the task itself was cancelled


class LiveStreamResponse(StreamingResponse):
    """The SSE response. If the client leaves before `final`, the run is cancelled."""

    def __init__(self, live: LiveRun, task: "asyncio.Task[None]", correlation_id: str) -> None:
        super().__init__(
            self._events(),
            media_type="text/event-stream",
            headers={**STREAM_HEADERS, "X-Correlation-Id": correlation_id},
        )
        self._live = live
        self._task = task
        self._final_sent = False

    async def _events(self) -> AsyncIterator[bytes]:
        """The response body: `tool` events and pings until the Response, then `final`."""
        while True:
            try:
                item = await asyncio.wait_for(self._live.queue.get(), PING_INTERVAL_S)
            except TimeoutError:
                yield PING
                continue
            if isinstance(item, Response):
                self._final_sent = True
                yield sse("final", final_data(item))
                return
            # OPENED was already taken by `stream_question` (always the first item, put once);
            # this check only narrows the type for mypy.
            if not isinstance(item, Opened):
                yield sse("tool", item)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        except ClientDisconnect:
            pass  # ASGI 2.4: a failed send; the client left, handled below like 2.3's disconnect
        finally:
            # Not the generator's `finally`: a body that never started would skip it.
            if not self._final_sent:
                self._live.cancel.set()  # the client left: Strands stops at its next checkpoint
            await asyncio.wait({self._task})  # the run releases the lock and the slot itself


async def drain_streams(running: StreamTasks, timeout_s: float = DRAIN_TIMEOUT_S) -> None:
    """At shutdown, before the clients close: ask every running stream to stop (its cancel
    signal, as a disconnect does) and wait a little for each to save and release."""
    for cancel in running.values():
        cancel.set()
    if running:
        await asyncio.wait(set(running), timeout=timeout_s)

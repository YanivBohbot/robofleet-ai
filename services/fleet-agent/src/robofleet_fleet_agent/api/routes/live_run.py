"""`LiveRun`: the link between a streamed question's run and the HTTP response that follows it.

The run (`routes/question.py`, in a background task) puts its progress in the queue; the response
(`routes/streamed_question.py`) sends it to the browser, and sets `cancel` if the client leaves.

Strands concept: `Agent.stream_async` is an async iterator over the run's events, and a
caller-owned `cancel_signal` stops the run cooperatively at its next checkpoint (strands 1.70.0,
`strands/agent/agent.py`).
"""

import asyncio
import threading
from collections.abc import Mapping
from typing import Any

from fastapi import Response

from ...config.json_logs import get_logger
from ..contract.stream_events import ToolEvent, ToolProgress

_log = get_logger("api")


class Opened:
    """The queue item that says: the agent started, the stream may open."""


OPENED = Opened()


class LiveRun:
    def __init__(self) -> None:
        # Unbounded: a few items a run. The last one is always the Response.
        self.queue: asyncio.Queue[Opened | ToolEvent | Response] = asyncio.Queue()
        self.cancel = threading.Event()  # set when the client left; shared with the deadline
        self._progress = ToolProgress(frozenset())  # replaced by `allow` before the run
        self._opened = False

    def allow(self, names: frozenset[str]) -> None:
        """The tools this run was given: the only ones a `tool` event may show."""
        self._progress = ToolProgress(names)

    def on_event(self, event: Mapping[str, Any]) -> None:
        """Each event `stream_async` yields: open the stream once, queue the public events.

        Never raises: an error here would stop Strands' loop mid-run (`agents/run_agent.py`
        `_run`); progress is best effort, the `final` event still comes."""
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

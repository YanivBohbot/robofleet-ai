"""Hook: one structured JSON log line per model call (duration, tokens, stop reason), no text.

The request line of `api/app.py` gives the totals of a run; these lines show each call behind
them, with the same `correlation_id`. Never logged: the prompt, the answer, tool inputs, the text
of an exception.

Strands concept: `BeforeModelCallEvent` and `AfterModelCallEvent`, fired around every attempt to
call the model, a failed or retried one included (strands 1.70.0, `strands/hooks/events.py`).

- The token usage is in `stop_response.message["metadata"]["usage"]`: the event loop puts it there
  just before it fires the event (`strands/event_loop/event_loop.py`).
- One start time is enough: this object serves one agent, whose model calls never overlap.
- After-callbacks run in reverse order of registration: this one runs before the retry strategy's,
  which sleeps, so a duration never includes the pause before a retry.
"""

import time
from typing import Any

from strands.hooks import AfterModelCallEvent, BeforeModelCallEvent, HookProvider, HookRegistry

from ..config.json_logs import get_logger
from ..context.request_context import fleet_request_from

_log = get_logger("model")


class ModelCallLog(HookProvider):
    def __init__(self) -> None:
        self._started: float | None = None

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeModelCallEvent, self.start_clock)
        registry.add_callback(AfterModelCallEvent, self.log_model_call)

    def start_clock(self, event: BeforeModelCallEvent) -> None:
        self._started = time.perf_counter()  # monotonic, like the request line's clock

    def log_model_call(self, event: AfterModelCallEvent) -> None:
        started, self._started = self._started, None
        response = event.stop_response  # None when the call failed
        usage = response.message.get("metadata", {}).get("usage") if response else None
        _log.info(
            "model call",
            extra={
                "fields": {
                    "correlation_id": fleet_request_from(event.invocation_state).correlation_id,
                    "duration_ms": None
                    if started is None
                    else round((time.perf_counter() - started) * 1000, 1),
                    "attempt_count": event.attempt_count,
                    "stop_reason": response.stop_reason if response else None,
                    "input_tokens": usage.get("inputTokens") if usage else None,
                    "output_tokens": usage.get("outputTokens") if usage else None,
                    # Present only when Bedrock read or wrote the prompt cache.
                    "cache_read_tokens": usage.get("cacheReadInputTokens") if usage else None,
                    "cache_write_tokens": usage.get("cacheWriteInputTokens") if usage else None,
                    "error_class": type(event.exception).__name__ if event.exception else None,
                }
            },
        )

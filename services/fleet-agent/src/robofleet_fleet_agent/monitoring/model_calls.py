"""Hook: one log line per model call (duration, tokens, why it stopped), without any text.

The request line (`request_log.py`) gives the totals; these lines show each call behind them, with
the same `correlation_id`.

Strands concept: `BeforeModelCallEvent` and `AfterModelCallEvent`, fired around every call to the
model, failed ones included.

- The tokens are in `stop_response.message["metadata"]["usage"]`, which Strands does not document.
- After-hooks run in reverse order, so this one runs before the retry strategy's, which sleeps: a
  duration never includes the pause.
- One start time is enough: this object serves one agent, whose model calls never overlap.
"""

import time
from typing import Any

from strands.hooks import AfterModelCallEvent, BeforeModelCallEvent, HookProvider, HookRegistry

from ..config.json_logs import get_logger
from ..tools.fleet_request import fleet_request_from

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

"""The log line of a request: ONE per question or decision, written when it ends.

`api/app.py` builds a `RequestLog` and gives it to the route. On the way, the checks note how far
the request went (`stage`, `caller`, `decision`...); the result (status, outcome, tokens...) is
filled in by the `record_*` methods, and `respond_and_log` (`api/routes/shared_steps.py`) writes
the line. It never holds the message, the answer or the token.
"""

import time
from dataclasses import dataclass, field

from ..config.json_logs import get_logger

_log = get_logger("api")


@dataclass
class RequestLog:
    """What the log line of one request will say."""

    message: str  # the text of the log line: which route it was
    path: str
    correlation_id: str
    started: float = field(default_factory=time.perf_counter)
    status: int = 500
    outcome: str = "error"
    refused: bool | None = None
    refusal_replaced: bool | None = None  # by the fixed text (`agent/agent_answer.py`)
    tools_used: list[str] = field(default_factory=list)
    stop_reason: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    decision: str | None = None  # approve or reject, on the approval route only
    stage: str = "auth"  # how far the request went
    slot_wait_ms: float | None = None
    caller: str | None = None  # the start of the token's hash
    error_class: str | None = None

    def record_run(
        self,
        *,
        stop_reason: str,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int | None,
        cache_write_tokens: int | None,
        refusal_replaced: bool,
    ) -> None:
        """How a finished agent run ended, and its token counts."""
        self.stop_reason = stop_reason
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.cache_read_tokens = cache_read_tokens
        self.cache_write_tokens = cache_write_tokens
        self.refusal_replaced = refusal_replaced

    def record_answer(self, *, outcome: str, refused: bool, tools_used: list[str]) -> None:
        self.status = 200
        self.outcome = outcome
        self.refused = refused
        self.tools_used = tools_used

    def record_problem(self, *, status: int, outcome: str, error_class: str | None) -> None:
        self.status = status
        self.outcome = outcome
        self.error_class = error_class

    def write(self) -> None:
        _log.info(
            self.message,
            extra={
                "fields": {
                    "status": self.status,
                    "outcome": self.outcome,
                    "refused": self.refused,
                    "refusal_replaced": self.refusal_replaced,
                    "tools_used": self.tools_used,
                    "stop_reason": self.stop_reason,
                    "input_tokens": self.input_tokens,
                    "output_tokens": self.output_tokens,
                    "cache_read_tokens": self.cache_read_tokens,
                    "cache_write_tokens": self.cache_write_tokens,
                    "decision": self.decision,
                    "duration_ms": round((time.perf_counter() - self.started) * 1000, 1),
                    "stage": self.stage,
                    "slot_wait_ms": self.slot_wait_ms,
                    "caller": self.caller,
                    "error_class": self.error_class,
                }
            },
        )

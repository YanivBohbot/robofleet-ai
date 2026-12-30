"""Around every POST request: an error becomes an HTTP answer, and ONE log line is written.

`app.py` builds a `RequestLog`, gives it to the route, and awaits the route through
`respond_and_log`. On the way, the checks note how far the request went (`stage`, `caller`,
`decision`...); its result (status, outcome, tokens...) is filled in by the `record_*` methods.

- The line never holds the message, the answer or the token: ARCHITECTURE.md 4.2.
- An unexpected error becomes a generic 500 and is not re-raised (uvicorn's traceback could echo
  request data).
"""

import time
from collections.abc import Awaitable
from dataclasses import dataclass, field

from fastapi import Response

from ..agents.answer import AgentAnswer
from ..config.json_logs import correlation_id_var, get_logger
from .contract.problems import Problem, problem_response
from .contract.schemas import ChatResponse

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

    def record_run(self, run: AgentAnswer) -> None:
        """The stop reason and token counts of a finished agent run."""
        self.stop_reason = run.stop_reason
        self.input_tokens = run.input_tokens
        self.output_tokens = run.output_tokens
        self.cache_read_tokens = run.cache_read_tokens
        self.cache_write_tokens = run.cache_write_tokens

    def record_answer(self, body: ChatResponse, outcome: str) -> None:
        self.status = 200
        self.outcome = outcome
        self.refused = body.refused
        self.tools_used = body.tools_used

    def record_problem(self, problem: Problem) -> None:
        self.status = problem.status
        self.outcome = problem.outcome
        self.error_class = problem.error_class

    def write(self) -> None:
        _log.info(
            self.message,
            extra={
                "fields": {
                    "status": self.status,
                    "outcome": self.outcome,
                    "refused": self.refused,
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


async def respond_and_log(log: RequestLog, route: Awaitable[Response]) -> Response:
    """Await the route. Whatever happens, there is one HTTP answer and one log line."""
    reset_token = correlation_id_var.set(log.correlation_id)
    try:
        return await route
    except Problem as problem:
        return _problem_answer(problem, log)
    except Exception as error:
        unexpected = Problem(
            500, "Internal error.", outcome="error", error_class=type(error).__name__
        )
        return _problem_answer(unexpected, log)
    finally:
        log.write()
        correlation_id_var.reset(reset_token)


def _problem_answer(problem: Problem, log: RequestLog) -> Response:
    log.record_problem(problem)
    return problem_response(
        problem.status,
        problem.detail,
        instance=log.path,
        correlation_id=log.correlation_id,
        headers=problem.headers,
        errors=problem.errors,
        extensions=problem.extensions,
    )

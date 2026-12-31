"""The steps a question and a decision share: plain functions the routes call.

- `respond_and_log`: around the whole route: always one HTTP answer and one log line.
- `overall_deadline`: the whole request ends within 30 s, else 504. The agent's own deadline ends
  `AGENT_DEADLINE_MARGIN_S` earlier, so a run stops cleanly before the hard one.
- `model_within_budget`: the model, if it is configured and the process may still call it.
- `agent_turn`: one user's runs take turns, and only a few agents run at once.
- `record_run`: the end of the agent's run, for the log line.

Who is calling is checked before, by `security/access_check.py`.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager

from fastapi import Response
from strands.models import Model

from ...agent.structured_output.agent_answer import AgentAnswer
from ...config.json_logs import correlation_id_var, get_logger
from ..contract.exception_to_http_error import AGENT_RUN_ERRORS, agent_run_problem, too_many
from ..contract.http_errors import Problem, problem_response
from ..request_log import RequestLog
from ..security.rate_limits import GLOBAL_KEY
from ..shared_resources import Resources

OVERALL_TIMEOUT_S = 30.0
# The agent's own deadline ends this much before the overall one, so a cancelled run still has
# time to return cleanly (504) instead of being cut by the outer timeout.
AGENT_DEADLINE_MARGIN_S = 2.0

_log = get_logger("chat")


async def respond_and_log(log: RequestLog, route: Awaitable[Response]) -> Response:
    """Await the route. Whatever happens, there is one HTTP answer and one log line.

    An unexpected error becomes a generic 500 and is not re-raised: uvicorn's traceback could echo
    request data."""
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
    log.record_problem(
        status=problem.status, outcome=problem.outcome, error_class=problem.error_class
    )
    return problem_response(
        problem.status,
        problem.detail,
        instance=log.path,
        correlation_id=log.correlation_id,
        headers=problem.headers,
        errors=problem.errors,
        extensions=problem.extensions,
    )


@asynccontextmanager
async def overall_deadline(seconds: float) -> AsyncIterator[float]:
    """What is inside the `async with` ends within `seconds`, else 504. Gives the end time."""
    ends_at = time.monotonic() + seconds
    try:
        async with asyncio.timeout(seconds) as deadline:
            yield ends_at
    except TimeoutError as error:
        if deadline.expired():
            raise Problem(
                504,
                "The assistant took too long to answer.",
                outcome="timeout",
                error_class="OverallTimeout",
            ) from error
        raise Problem(  # another timeout, raised by something inside
            503,
            "The assistant is unavailable.",
            outcome="unavailable",
            error_class=type(error).__name__,
        ) from error


def agent_time_left_s(ends_at: float) -> float:
    """The agent's own deadline. Read it when the agent starts: the checks also take time."""
    return max(ends_at - time.monotonic() - AGENT_DEADLINE_MARGIN_S, 0.1)


def model_within_budget(resources: Resources, *, log_missing: bool) -> Model:
    """The model: 503 without AWS credentials, 429 when the process-wide budget is spent."""
    if resources.model is None:
        if log_missing:
            _log.error("chat unavailable: no AWS credentials were found at startup")
        raise Problem(
            503,
            "The assistant is unavailable.",
            outcome="llm_not_configured",
            error_class="NoAwsCredentials",
        )
    wait_s = resources.llm_limiter.check(GLOBAL_KEY)
    if wait_s is not None:
        raise too_many(wait_s, "rate_limited_global")
    return resources.model


@asynccontextmanager
async def agent_turn(user_id: str, resources: Resources, log: RequestLog) -> AsyncIterator[None]:
    """Wait for the user's turn, then for an agent slot; hold both while the agent runs.

    What the agent raises inside becomes its HTTP problem
    (`contract/exception_to_http_error.py`)."""
    log.stage = "waiting_for_slot"
    queued = time.perf_counter()
    try:
        async with resources.memory.hold(user_id), resources.runs:
            log.slot_wait_ms = round((time.perf_counter() - queued) * 1000, 1)
            log.stage = "agent"
            yield
    except AGENT_RUN_ERRORS as error:
        raise agent_run_problem(error) from error


def record_run(log: RequestLog, run: AgentAnswer) -> None:
    log.record_run(
        stop_reason=run.stop_reason,
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        cache_read_tokens=run.cache_read_tokens,
        cache_write_tokens=run.cache_write_tokens,
        refusal_replaced=run.refusal_replaced,
    )

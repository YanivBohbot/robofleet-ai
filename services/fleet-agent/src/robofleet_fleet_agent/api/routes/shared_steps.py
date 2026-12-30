"""The steps a question and a decision share around the agent: plain functions the routes call.

- `overall_deadline`: the whole request ends within 30 s, else 504. The agent's own deadline ends
  `AGENT_DEADLINE_MARGIN_S` earlier, so a run stops cleanly before the hard one.
- `model_within_budget`: the model, if it is configured and the process may still call it.
- `agent_turn`: one user's runs take turns, and only a few agents run at once.

Who is calling is checked before, by `security/access_check.py`.
"""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from strands.models import Model

from ...config.json_logs import get_logger
from ..contract.error_mapping import AGENT_RUN_ERRORS, agent_run_problem, too_many
from ..contract.problems import Problem
from ..request_log import RequestLog
from ..resources import Resources
from ..security.rate_limits import GLOBAL_KEY

OVERALL_TIMEOUT_S = 30.0
# The agent's own deadline ends this much before the overall one, so a cancelled run still has
# time to return cleanly (504) instead of being cut by the outer timeout.
AGENT_DEADLINE_MARGIN_S = 2.0

_log = get_logger("chat")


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

    What the agent raises inside becomes its HTTP problem (`contract/error_mapping.py`)."""
    log.stage = "waiting_for_slot"
    queued = time.perf_counter()
    try:
        async with resources.memory.hold(user_id), resources.runs:
            log.slot_wait_ms = round((time.perf_counter() - queued) * 1000, 1)
            log.stage = "agent"
            yield
    except AGENT_RUN_ERRORS as error:
        raise agent_run_problem(error) from error

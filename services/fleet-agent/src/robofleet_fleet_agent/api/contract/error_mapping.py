"""Exceptions of the backend, the memory and the model, mapped to their HTTP problem.

The error table of the agent's run (`agent_run_problem`, used by `routes/shared_steps.py`) and of
the backend's checks (`backend_problem`, used by `security/access_check.py`). The caller sees a
fixed, generic detail, never the exception text; the class name goes only to the log line
(`Problem.error_class`).

Strands concept: the SDK's exception types (`strands/types/exceptions.py`), such as
`ModelThrottledException` and `ContextWindowOverflowException`, are model failures here: 503.

- A refused token is 401 with the RFC 6750 challenge; a valid token whose role is refused is 403
  (never reported as a bad token); any other backend failure is 503.
- A pending proposal is 409, the agent's deadline 504.
"""

import math

from botocore.exceptions import BotoCoreError, ClientError
from strands.types.exceptions import (
    ContextWindowOverflowException,
    EventLoopException,
    ModelThrottledException,
    SnapshotException,
    StorageError,
    StructuredOutputException,
)

from ...agent.pending_proposals import ApprovalPendingError
from ...agent.run_agent import AgentDeadlineExceededError
from ...tools.data_sources import BackendAuthError, BackendError, BackendForbiddenError
from .problems import Problem
from .responses import needs_approval

MODEL_ERRORS = (
    ModelThrottledException,
    EventLoopException,
    StructuredOutputException,
    ContextWindowOverflowException,
    BotoCoreError,
    ClientError,
)
# Everything `agent_run_problem` maps; any other exception (a `Problem`, `UnknownApprovalError`,
# a `TimeoutError` of the overall deadline) goes through unchanged.
AGENT_RUN_ERRORS = (
    ApprovalPendingError,
    BackendError,
    StorageError,
    SnapshotException,
    AgentDeadlineExceededError,
    *MODEL_ERRORS,
)

# RFC 6750 section 3: a 401 tells the client which scheme to use, and why the token failed.
INVALID_TOKEN_CHALLENGE = {"WWW-Authenticate": 'Bearer error="invalid_token"'}


def too_many(wait_s: float, outcome: str) -> Problem:
    """A 429 with `Retry-After`; `outcome` names which limit refused the request."""
    return Problem(
        429,
        "Too many requests. Retry later.",
        outcome=outcome,
        headers={"Retry-After": retry_after_header(wait_s)},
    )


def retry_after_header(seconds: float) -> str:
    """The `Retry-After` value: whole seconds, at least 1."""
    return str(max(1, math.ceil(seconds)))


def backend_problem(
    error: BackendError, *, refused_outcome: str, forbidden: tuple[str, str] | None = None
) -> Problem:
    """401 (token refused), 403 (`forbidden` = detail, outcome; None: no 403) or 503."""
    if isinstance(error, BackendAuthError):
        return Problem(
            401,
            "The token was refused.",
            outcome=refused_outcome,
            headers=INVALID_TOKEN_CHALLENGE,
        )
    if forbidden is not None and isinstance(error, BackendForbiddenError):
        # A valid token whose role the backend refuses: not a bad token, so 403, not 401.
        detail, forbidden_outcome = forbidden
        return Problem(403, detail, outcome=forbidden_outcome)
    return Problem(
        503,
        "The fleet backend is unavailable.",
        outcome="backend_unavailable",
        error_class=type(error).__name__,
    )


def agent_run_problem(error: Exception) -> Problem:
    """The problem for one of `AGENT_RUN_ERRORS`, raised while the agent ran."""
    if isinstance(error, ApprovalPendingError):
        return Problem(
            409,
            "A maintenance proposal is waiting for a decision: approve or reject it first.",
            outcome="approval_pending",
            extensions={"needs_approval": needs_approval(error.pending).model_dump()},
        )
    if isinstance(error, BackendError):
        # No 403 branch: a tool's 403 during the run is reported as the backend failing (503).
        return backend_problem(error, refused_outcome="token_refused_during_run")
    if isinstance(error, (StorageError, SnapshotException)):
        # The memory could not be read (while the agent was built) or saved (after the run).
        # An unreadable snapshot at restore is already reset in `agent/build_agent.py`;
        # what reaches here is a storage failure, or a snapshot that could not be written.
        return Problem(
            503,
            "The assistant's memory is unavailable.",
            outcome="memory_unavailable",
            error_class=type(error).__name__,
        )
    if isinstance(error, AgentDeadlineExceededError):
        return Problem(
            504,
            "The assistant took too long to answer.",
            outcome="timeout",
            error_class="AgentDeadline",
        )
    # The rest of `AGENT_RUN_ERRORS`: `MODEL_ERRORS`.
    return Problem(
        503,
        "The assistant is unavailable.",
        outcome="llm_unavailable",
        error_class=type(error).__name__,
    )

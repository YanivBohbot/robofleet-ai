"""Exceptions of the backend, the memory and the model, mapped to their HTTP problem.

Role in the architecture: the error table of `pipeline/steps.py` (step 3i, `agent_run_problem`)
and `security/access_check.py` (step 3c, `backend_problem`). Each
mapping keeps the caller-facing detail fixed and generic (never the exception text); the class
name goes only to the log line (`Outcome.error_class`). A refused token is 401 with the RFC 6750
challenge, a valid token whose role is refused is 403 (never reported as a bad token), and any
other backend failure is 503.

Contents:
- `MODEL_ERRORS`: the Bedrock and Strands model failures (503).
- `AGENT_RUN_ERRORS`: every exception `agent_run_problem` maps.
- `INVALID_TOKEN_CHALLENGE`: the `WWW-Authenticate` header of a 401.
- `too_many`: a 429 with `Retry-After`.
- `backend_problem`: a backend error as 401, 403 or 503.
- `agent_run_problem`: an error raised while the agent ran, as 409, 401, 503 or 504.
"""

from botocore.exceptions import BotoCoreError, ClientError
from strands.types.exceptions import (
    ContextWindowOverflowException,
    EventLoopException,
    MaxTokensReachedException,
    ModelThrottledException,
    SnapshotException,
    StorageError,
    StructuredOutputException,
)

from ...agents.approval_state import ApprovalPendingError
from ...agents.fleet_assistant import AgentDeadlineExceededError
from ...tools.api.backend_client import BackendAuthError, BackendError, BackendForbiddenError
from ..security.rate_limits import retry_after_header
from .problems import Problem
from .responses import Outcome, needs_approval

MODEL_ERRORS = (
    ModelThrottledException,
    EventLoopException,
    StructuredOutputException,
    ContextWindowOverflowException,
    MaxTokensReachedException,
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


def backend_problem(
    error: BackendError,
    outcome: Outcome,
    *,
    refused_outcome: str,
    forbidden: tuple[str, str] | None = None,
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
    outcome.error_class = type(error).__name__
    return Problem(503, "The fleet backend is unavailable.", outcome="backend_unavailable")


def agent_run_problem(error: Exception, outcome: Outcome) -> Problem:
    """The problem for one of `AGENT_RUN_ERRORS` raised while the agent ran (step i)."""
    if isinstance(error, ApprovalPendingError):
        return Problem(
            409,
            "A maintenance proposal is waiting for a decision: approve or reject it first.",
            outcome="approval_pending",
            extensions={"needs_approval": needs_approval(error.pending).model_dump()},
        )
    if isinstance(error, BackendError):
        # No 403 branch: a tool's 403 during the run is reported as the backend failing (503).
        return backend_problem(error, outcome, refused_outcome="token_refused_during_run")
    if isinstance(error, (StorageError, SnapshotException)):
        # The memory could not be read (while the agent was built) or saved (after the run).
        # An unreadable snapshot at restore is already reset in `agents/builder.py`;
        # what reaches here is a storage failure, or a snapshot that could not be written.
        outcome.error_class = type(error).__name__
        return Problem(503, "The assistant's memory is unavailable.", outcome="memory_unavailable")
    if isinstance(error, AgentDeadlineExceededError):
        outcome.error_class = "AgentDeadline"
        return Problem(504, "The assistant took too long to answer.", outcome="timeout")
    # The rest of `AGENT_RUN_ERRORS`: `MODEL_ERRORS`.
    outcome.error_class = type(error).__name__
    return Problem(503, "The assistant is unavailable.", outcome="llm_unavailable")

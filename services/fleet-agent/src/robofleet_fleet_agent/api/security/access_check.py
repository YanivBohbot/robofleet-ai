"""Who may use the assistant: the backend says who is asking, then the per-user limit.

Steps 3b to 3d of `pipeline/chat_pipeline.py`, and the approver role check of the approve route
(ADR-0020). The backend, not the JWT, decides, and it is asked before any model call, so
anonymous callers cannot spend Bedrock money.

- Both checks are `GET /api/v1/auth/me`, never cached: 401 bad token, 403 role refused, 503 down
  or an answer that cannot be read.
- `check_approver` asks again, inside the user's lock, because the role can change after the
  proposal; only `approve` needs it (`reject` does not, or a user could stay stuck).
"""

from dataclasses import dataclass

from ...tools.backend.backend_client import BackendClient, BackendError
from ...tools.sql.propose_maintenance import APPROVER_ROLES
from ..contract.error_mapping import backend_problem, too_many
from ..contract.problems import Problem
from ..contract.responses import Outcome
from .rate_limits import GLOBAL_KEY, RateLimiter

APPROVER_FORBIDDEN = ("This account may not approve maintenance.", "approver_forbidden")
USER_FORBIDDEN = ("This account may not use the assistant.", "token_forbidden")


@dataclass
class AccessCheck:
    """The checks that ask the backend: who the caller is (steps 3b to 3d) and the approver role."""

    backend: BackendClient
    preauth_limiter: RateLimiter  # process-wide, one key, just before the backend is asked
    user_limiter: RateLimiter  # after it, key = the user's id

    async def authenticate(
        self, token: str, correlation_id: str, outcome: Outcome
    ) -> tuple[str, str]:
        """Steps b to d: the shared limit, who is asking, their own limit. Returns the user's id
        (`sub`) and current role."""
        outcome.stage = "token_check"
        wait_s = self.preauth_limiter.check(GLOBAL_KEY)
        if wait_s is not None:
            raise too_many(wait_s, "rate_limited_preauth")
        subject, role = await self._ask_backend(token, correlation_id, outcome, USER_FORBIDDEN)
        wait_s = self.user_limiter.check(subject)
        if wait_s is not None:
            raise too_many(wait_s, "rate_limited_user")
        return subject, role

    async def check_approver(self, token: str, correlation_id: str, outcome: Outcome) -> None:
        """403 unless the caller's role, asked now, may approve maintenance."""
        outcome.stage = "role_check"
        _, role = await self._ask_backend(token, correlation_id, outcome, APPROVER_FORBIDDEN)
        if role not in APPROVER_ROLES:
            detail, forbidden_outcome = APPROVER_FORBIDDEN
            raise Problem(403, detail, outcome=forbidden_outcome)

    async def _ask_backend(
        self, token: str, correlation_id: str, outcome: Outcome, forbidden: tuple[str, str]
    ) -> tuple[str, str]:
        """The caller's `(sub, role)`, or the problem that says why the backend did not tell."""
        try:
            return await self.backend.caller_role(token=token, correlation_id=correlation_id)
        except BackendError as error:
            raise backend_problem(
                error, outcome, refused_outcome="token_refused", forbidden=forbidden
            ) from error

"""Who may use the assistant: the backend's verdict on the token, then the per-user limit.

Steps 3b to 3d of `pipeline/chat_pipeline.py`, and the approver role check of the approve route
(ADR-0020). The backend, not the JWT, decides, and it is asked before any model call, so
anonymous callers cannot spend Bedrock money.

- A token accepted less than one TTL ago skips the pre-auth bucket and the backend call
  (`security/token_cache.py`); an acceptance discarded while in flight is not cached.
- The backend check is `GET /api/v1/robots?limit=1`: 401 bad token, 403 role refused, 503 down.
- `check_approver` asks the backend every time, never cached, inside the user's lock; only
  `approve` needs the role (`reject` does not, or a user could stay stuck on a proposal).
"""

from dataclasses import dataclass

from ...tools.backend.backend_client import BackendClient, BackendError
from ..contract.error_mapping import backend_problem, too_many
from ..contract.problems import Problem
from ..contract.responses import Outcome
from .rate_limits import GLOBAL_KEY, RateLimiter, jwt_expiry, user_key
from .token_cache import VerifiedTokenCache

# Roles the backend must report for an approval (ADR-0020). Same spelling as the backend's `Role`.
APPROVER_ROLES = frozenset({"MAINTENANCE_ENGINEER", "ADMIN"})
APPROVER_FORBIDDEN = ("This account may not approve maintenance.", "approver_forbidden")
USER_FORBIDDEN = ("This account may not use the assistant.", "token_forbidden")


@dataclass
class AccessCheck:
    """The checks that ask the backend: who the caller is (steps 3b to 3d) and the approver role."""

    backend: BackendClient
    preauth_limiter: RateLimiter  # process-wide, one key, just before the backend token check
    user_limiter: RateLimiter  # after it, key = JWT `sub` hash
    verified_tokens: VerifiedTokenCache  # hashes of tokens the backend accepted recently

    async def authenticate(
        self, token: str, caller: str, correlation_id: str, outcome: Outcome
    ) -> None:
        """Steps b to d: the backend accepts the token (or did recently), then the user limit."""
        outcome.stage = "token_check"
        if not self.verified_tokens.contains(caller):
            await self._check_token(token, caller, correlation_id, outcome)
        # The backend has verified this token's signature (now or within the cache TTL), so its
        # `sub` is the real user.
        wait_s = self.user_limiter.check(user_key(token))
        if wait_s is not None:
            raise too_many(wait_s, "rate_limited_user")

    async def _check_token(
        self, token: str, caller: str, correlation_id: str, outcome: Outcome
    ) -> None:
        """Steps b' and c: the shared pre-auth bucket, then the backend's verdict on the token."""
        wait_s = self.preauth_limiter.check(GLOBAL_KEY)
        if wait_s is not None:
            raise too_many(wait_s, "rate_limited_preauth")
        # Taken before the request leaves: a discard that happens while it is in flight wins.
        ticket = self.verified_tokens.start_check()
        try:
            await self.backend.validate_token(token=token, correlation_id=correlation_id)
        except BackendError as error:
            raise backend_problem(
                error, outcome, refused_outcome="token_refused", forbidden=USER_FORBIDDEN
            ) from error
        # Never trusted past the token's own `exp` (the backend has just accepted these bytes).
        self.verified_tokens.add(caller, ticket=ticket, expires_at_epoch_s=jwt_expiry(token))

    async def check_approver(
        self, token: str, subject: str | None, correlation_id: str, outcome: Outcome
    ) -> None:
        """The backend, not the JWT, says who the caller is and which role they have."""
        outcome.stage = "role_check"
        try:
            sub, role = await self.backend.caller_role(token=token, correlation_id=correlation_id)
        except BackendError as error:
            raise backend_problem(
                error, outcome, refused_outcome="token_refused", forbidden=APPROVER_FORBIDDEN
            ) from error
        if role not in APPROVER_ROLES or sub != subject:
            detail, forbidden_outcome = APPROVER_FORBIDDEN
            raise Problem(403, detail, outcome=forbidden_outcome)

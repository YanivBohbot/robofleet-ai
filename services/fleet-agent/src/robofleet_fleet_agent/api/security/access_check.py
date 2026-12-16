"""Who may use the assistant: the backend's verdict on the token, then the per-user limit.

Role in the architecture: steps 3b to 3d of `pipeline/steps.py` (both routes, called from
`pipeline/chat.py` and `pipeline/approval.py`), and the approver role check of
`POST /assistant/v1/chat/approve` (ADR-0020). The backend, not the JWT, decides: it is asked
before any model call, so anonymous callers cannot spend Bedrock money.

- A token the backend accepted less than `FLEET_AGENT_TOKEN_CACHE_TTL_S` seconds ago (and before
  its JWT `exp`; a SHA-256 hash in `security/token_cache.py`) skips the next two checks. This
  DELAYS a lockout through the shared pre-auth bucket by up to one TTL, it does not prevent it
  (loopback-only binding is the mitigation, ADR-0017).
- The PRE-AUTH limit (`FLEET_AGENT_PREAUTH_PER_MINUTE`, one process-wide bucket) caps the backend
  token checks: the per-token limit is keyed on a token nobody has verified yet, so made-up
  tokens each get a fresh bucket; this shared one caps what they can make the backend do.
- The backend accepts the token (`GET /api/v1/robots?limit=1`), else 401 (403 if the token is
  valid but its role is refused, 503 if the backend is down). Only an accepted token is cached,
  unless a run discarded it while this check was in flight (`VerifiedTokenCache.start_check`).
- The per-user limit keys on the JWT `sub`, trusted only because the backend verified the token.

The approver role (`check_approver`) is asked every time, never cached, inside the user's lock
right before the resume, so a role removed while the request waited for the lock counts. Only
`approve` asks it: `reject` needs no role (whoever got a proposal may decline it, else a role that
cannot approve would stay stuck on it).

Contents:
- `APPROVER_ROLES`: the roles the backend must report for an approval.
- `APPROVER_FORBIDDEN`, `USER_FORBIDDEN`: the (detail, log outcome) of each 403.
- `AccessCheck`: the checks that ask the backend:
  - `authenticate`: steps 3b to 3d;
  - `_check_token`: steps 3b' and 3c (pre-auth bucket, backend verdict, cache the acceptance);
  - `check_approver`: the caller's identity and role from the backend, else 403.
"""

from dataclasses import dataclass

from ...tools.api.backend_client import BackendClient, BackendError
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

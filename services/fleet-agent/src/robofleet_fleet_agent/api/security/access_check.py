"""Who may use the assistant, and how often: three plain functions the routes call in order.

`check_token` (its shape and its own limit), then `check_user` (the backend says who is asking),
and for an approval `check_approver` (ADR-0020). The backend, not the JWT, decides, and it is
asked before any model call, so anonymous callers cannot spend Bedrock money.

- Both backend checks are `GET /api/v1/auth/me`, never cached: 401 bad token, 403 role refused,
  503 down or an answer that cannot be read.
- `check_approver` asks again, inside the user's lock, because the role can change after the
  proposal; only `approve` needs it (`reject` does not, or a user could stay stuck).
"""

from fastapi import Request

from ...monitoring.request_log import RequestLog
from ...tools.data_sources import BackendError
from ...tools.maintenance.propose_maintenance import APPROVER_ROLES
from ..contract.error_mapping import backend_problem, too_many
from ..contract.problems import Problem
from ..resources import Resources
from .bearer_token import bearer_token
from .rate_limits import GLOBAL_KEY, caller_key

APPROVER_FORBIDDEN = ("This account may not approve maintenance.", "approver_forbidden")
USER_FORBIDDEN = ("This account may not use the assistant.", "token_forbidden")


def check_token(request: Request, resources: Resources, log: RequestLog) -> str:
    """The caller's token: a valid shape, and not used too often. No input or output yet."""
    token = bearer_token(request)
    caller = caller_key(token)
    log.caller = caller[:12]
    wait_s = resources.token_limiter.check(caller)
    if wait_s is not None:
        raise too_many(wait_s, "rate_limited")
    return token


async def check_user(token: str, resources: Resources, log: RequestLog) -> tuple[str, str]:
    """Who is asking: the user's id and current role. Also the shared limit and the user's own."""
    log.stage = "token_check"
    wait_s = resources.preauth_limiter.check(GLOBAL_KEY)
    if wait_s is not None:
        raise too_many(wait_s, "rate_limited_preauth")
    user_id, role = await _ask_backend(token, resources, log, USER_FORBIDDEN)
    wait_s = resources.user_limiter.check(user_id)
    if wait_s is not None:
        raise too_many(wait_s, "rate_limited_user")
    return user_id, role


async def check_approver(token: str, resources: Resources, log: RequestLog) -> None:
    """403 unless the caller's role, asked now, may approve maintenance."""
    log.stage = "role_check"
    _, role = await _ask_backend(token, resources, log, APPROVER_FORBIDDEN)
    if role not in APPROVER_ROLES:
        detail, forbidden_outcome = APPROVER_FORBIDDEN
        raise Problem(403, detail, outcome=forbidden_outcome)


async def _ask_backend(
    token: str, resources: Resources, log: RequestLog, forbidden: tuple[str, str]
) -> tuple[str, str]:
    """The caller's id and role, or the problem that says why the backend did not tell."""
    try:
        return await resources.backend.caller_role(token=token, correlation_id=log.correlation_id)
    except BackendError as error:
        raise backend_problem(
            error, refused_outcome="token_refused", forbidden=forbidden
        ) from error

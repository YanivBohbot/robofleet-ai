"""Backend adapter: GET-only calls to the NestJS public API, with the CALLER's own token.

The only way the agent reads business data. It never reads the
backend's databases or Redis (single writer per store, ADR-0007): it sees exactly what the caller
could see through `GET /api/v1/...`, with the caller's role, and the backend's RBAC applies to
every call. Only GET requests exist in this module, so no code path can change state.

One shared `httpx.AsyncClient` (created in the app lifespan), 3 s timeout per call, no redirects,
no proxy or .netrc from the environment (`trust_env=False`).
The token goes in the Authorization header only: it is never logged, never put in an error
message and never given to the model (it travels in `context/request_context.py`).

First written for the removed LangChain assistant (ADR-0016).
"""

import json
from typing import Any

import httpx

from ...config.json_logs import get_logger

BACKEND_TIMEOUT_S = 3.0
# A live snapshot holds at most 2,000 robots (openapi listLiveStates), about 600 KB of JSON.
MAX_RESPONSE_BYTES = 2 * 1024 * 1024

# What a second try may fix: no connection, a timeout, a connection the backend dropped
# (httpx 0.29.0 `RemoteProtocolError`, e.g. an idle one closed by a restart).
TRANSIENT_HTTP_ERRORS = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)

_log = get_logger("backend")


class BackendError(Exception):
    """Base class. Messages never carry the token or the response body."""


class BackendAuthError(BackendError):
    """The backend answered 401: the caller's token is missing, invalid or expired."""


class BackendForbiddenError(BackendError):
    """The backend answered 403: the token is valid, but its role may not read this resource.

    Deliberately NOT a `BackendAuthError`: a valid token must not be reported as a bad one. The
    API answers 403 when it happens on the token check; during a tool call the model is told
    "forbidden" (`middleware/backend_errors.py`) and the run goes on (it never stops the request
    the way a 401 or an outage does)."""


class BackendUnavailableError(BackendError):
    """No usable answer: an unexpected status, an unreadable body, or `BackendTransientError`."""


class BackendTransientError(BackendUnavailableError):
    """The backend did not answer (network error, timeout) or answered 5xx: it may recover.

    The only failure `middleware/backend_errors.py` tries again. The others (an unexpected status,
    an unreadable or oversized body) would most likely fail the same way."""


class BackendRejectedError(BackendError):
    """The backend answered 400: the parameters were refused (the model gets a data error)."""


def create_http_client(
    base_url: str, transport: httpx.AsyncBaseTransport | None = None
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=base_url,
        timeout=httpx.Timeout(BACKEND_TIMEOUT_S),
        follow_redirects=False,
        # No proxy, CA bundle or .netrc from the environment: the caller's token goes straight to
        # the configured backend origin, never to an HTTP(S)_PROXY someone set (as the simulator).
        trust_env=False,
        transport=transport,
        headers={"Accept": "application/json", "User-Agent": "robofleet-fleet-agent"},
    )


def _required(body: dict[str, Any] | None) -> dict[str, Any]:
    # Without allow_not_found a 404 already raised BackendUnavailableError: this narrows the type.
    if body is None:
        raise BackendUnavailableError("unexpected empty response")
    return body


class BackendClient:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self._http = http

    async def _get(
        self,
        path: str,
        *,
        token: str,
        correlation_id: str,
        params: dict[str, str | int] | None = None,
        allow_not_found: bool = False,
    ) -> dict[str, Any] | None:
        headers = {"Authorization": f"Bearer {token}", "X-Correlation-Id": correlation_id}
        try:
            response = await self._http.get(path, params=params, headers=headers)
        except Exception as error:
            # httpx.HTTPError, but also anything unexpected (httpx.InvalidURL is not an HTTPError):
            # no raw exception may reach Strands, which would show its text to the model. The text
            # may hold the URL, never the headers; only the class is logged and kept.
            _log.warning(
                "backend call failed",
                extra={"fields": {"path": path, "error_class": type(error).__name__}},
            )
            message = f"GET {path}: {type(error).__name__}"
            if isinstance(error, TRANSIENT_HTTP_ERRORS):
                raise BackendTransientError(message) from None
            # A bug or a bad setting (InvalidURL, RuntimeError...): it would fail the same way.
            raise BackendUnavailableError(message) from None

        status = response.status_code
        if status == 401:
            raise BackendAuthError(f"GET {path}: 401")
        if status == 403:
            raise BackendForbiddenError(f"GET {path}: 403")
        if status == 404 and allow_not_found:
            return None
        if status == 400:
            raise BackendRejectedError(f"GET {path}: 400")
        if status != 200:
            _log.warning("backend error status", extra={"fields": {"path": path, "status": status}})
            unavailable = BackendTransientError if status >= 500 else BackendUnavailableError
            raise unavailable(f"GET {path}: {status}")
        if len(response.content) > MAX_RESPONSE_BYTES:
            raise BackendUnavailableError(f"GET {path}: response too large")
        try:
            body = json.loads(response.content)
        except (ValueError, RecursionError):
            # RecursionError: deeply nested JSON ("[[[[..."), well under the size cap, makes the
            # C parser give up. Not an httpx or JSON error, so it needs naming here.
            raise BackendUnavailableError(f"GET {path}: invalid JSON") from None
        if not isinstance(body, dict):
            raise BackendUnavailableError(f"GET {path}: unexpected body")
        return body

    async def validate_token(self, *, token: str, correlation_id: str) -> None:
        """Raise BackendAuthError if the backend refuses the token (any role may list robots)."""
        await self._get(
            "/api/v1/robots", token=token, correlation_id=correlation_id, params={"limit": 1}
        )

    async def caller_role(self, *, token: str, correlation_id: str) -> tuple[str, str]:
        """`(sub, role)` of the caller, as the backend reports them: `GET /api/v1/auth/me`.

        The approve route's authorization (ADR-0020): the role comes from the backend, which is
        the only authority (ADR-0011), not from the JWT claims this service cannot verify. Asked
        on every approval, never cached. Fails closed: 401 raises `BackendAuthError`, anything
        but a 200 with two non-empty strings raises `BackendUnavailableError`.

        The backend reads the role from its user store on every call (openapi `getCurrentUser`)."""
        body = _required(
            await self._get("/api/v1/auth/me", token=token, correlation_id=correlation_id)
        )
        sub, role = body.get("sub"), body.get("role")
        if not isinstance(sub, str) or not isinstance(role, str) or not sub or not role:
            raise BackendUnavailableError("GET /api/v1/auth/me: unexpected body")
        return sub, role

    async def robot(
        self, *, token: str, correlation_id: str, robot_id: str
    ) -> dict[str, Any] | None:
        """The registry entry of one robot; None when it is not registered (404).

        Used as the access check of the SQL and Kafka tools: if the caller's token cannot read
        `GET /api/v1/robots/{robot_id}`, those tools read nothing about that robot."""
        return await self._get(
            f"/api/v1/robots/{robot_id}",
            token=token,
            correlation_id=correlation_id,
            allow_not_found=True,
        )

    async def fleet_live(
        self, *, token: str, correlation_id: str, site_id: str | None
    ) -> dict[str, Any]:
        params: dict[str, str | int] = {} if site_id is None else {"site_id": site_id}
        body = await self._get(
            "/api/v1/robots/live", token=token, correlation_id=correlation_id, params=params
        )
        return _required(body)

    async def robot_live(
        self, *, token: str, correlation_id: str, robot_id: str
    ) -> dict[str, Any] | None:
        """None when the robot is not registered (404)."""
        return await self._get(
            f"/api/v1/robots/{robot_id}/live",
            token=token,
            correlation_id=correlation_id,
            allow_not_found=True,
        )

    async def robots_page(
        self,
        *,
        token: str,
        correlation_id: str,
        site_id: str | None,
        model: str | None,
        cursor: str | None,
        limit: int,
    ) -> dict[str, Any]:
        params: dict[str, str | int] = {"limit": limit}
        if site_id is not None:
            params["site_id"] = site_id
        if model is not None:
            params["model"] = model
        if cursor is not None:
            params["cursor"] = cursor
        body = await self._get(
            "/api/v1/robots", token=token, correlation_id=correlation_id, params=params
        )
        return _required(body)

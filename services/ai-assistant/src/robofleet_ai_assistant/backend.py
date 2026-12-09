"""Backend adapter: GET-only calls to the NestJS public API, with the caller's own token.

The assistant never reads a database or Redis (single writer per store, ADR-0007): it sees what
the caller could see through `GET /api/v1/...`, with the caller's role. Only GET requests exist
in this module, so no code path can change state through the backend.

One shared `httpx.AsyncClient` (created in the app lifespan), 3 s timeout per call, no redirects.
The token is sent in the Authorization header only: it is never logged, never put in an error
message, and never passed to the model.
"""

import json
from typing import Any

import httpx

from .logs import get_logger

BACKEND_TIMEOUT_S = 3.0
# A live snapshot holds at most 2,000 robots (openapi listLiveStates), about 600 KB of JSON.
MAX_RESPONSE_BYTES = 2 * 1024 * 1024

_log = get_logger("backend")


class BackendError(Exception):
    """Base class. Messages never carry the token or the response body."""


class BackendAuthError(BackendError):
    """The backend answered 401 or 403: the caller's token is missing, invalid or expired."""


class BackendUnavailableError(BackendError):
    """Network error, timeout, 5xx, an unexpected status or an unreadable body."""


class BackendRejectedError(BackendError):
    """The backend answered 400: the parameters were refused (the model gets a data error)."""


def create_http_client(
    base_url: str, transport: httpx.AsyncBaseTransport | None = None
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=base_url,
        timeout=httpx.Timeout(BACKEND_TIMEOUT_S),
        follow_redirects=False,
        transport=transport,
        headers={"Accept": "application/json", "User-Agent": "robofleet-ai-assistant"},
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
        except httpx.HTTPError as error:
            # The exception text may hold the URL, never the headers; log the class only.
            _log.warning(
                "backend call failed",
                extra={"fields": {"path": path, "error_class": type(error).__name__}},
            )
            raise BackendUnavailableError(f"GET {path}: {type(error).__name__}") from error

        status = response.status_code
        if status in (401, 403):
            raise BackendAuthError(f"GET {path}: {status}")
        if status == 404 and allow_not_found:
            return None
        if status == 400:
            raise BackendRejectedError(f"GET {path}: 400")
        if status != 200:
            _log.warning("backend error status", extra={"fields": {"path": path, "status": status}})
            raise BackendUnavailableError(f"GET {path}: {status}")
        if len(response.content) > MAX_RESPONSE_BYTES:
            raise BackendUnavailableError(f"GET {path}: response too large")
        try:
            body = json.loads(response.content)
        except ValueError as error:
            raise BackendUnavailableError(f"GET {path}: invalid JSON") from error
        if not isinstance(body, dict):
            raise BackendUnavailableError(f"GET {path}: unexpected body")
        return body

    async def validate_token(self, *, token: str, correlation_id: str) -> None:
        """Raise BackendAuthError if the backend refuses the token (any role may list robots)."""
        await self._get(
            "/api/v1/robots", token=token, correlation_id=correlation_id, params={"limit": 1}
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

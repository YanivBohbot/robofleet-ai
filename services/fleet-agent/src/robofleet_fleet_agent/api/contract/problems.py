"""HTTP errors as RFC 9457 problem details (`application/problem+json`).

Role in the architecture: every error the API returns goes through `problem_response`, so the
shape is the same as the backend's. Any step raises a `Problem`; `api/app.py` (`_serve` and the
exception handlers) turns it into the response. A `Problem` carries the status, a
public detail and an internal `outcome` label for the log line. Error bodies never carry
internal details (no exception text, no rejected input). `extensions` adds RFC 9457 extension
members, e.g. the pending `needs_approval` of a 409 (ADR-0020).

Contents:
- `PROBLEM_CONTENT_TYPE`: `application/problem+json`.
- `Problem`: the exception a step raises for an HTTP error.
- `problem_response`: the problem details response (with the correlation id header).
- `validation_errors`: Pydantic errors as field and message only, never the rejected input.
"""

from http import HTTPStatus
from typing import Any

from fastapi.responses import JSONResponse
from pydantic import ValidationError

PROBLEM_CONTENT_TYPE = "application/problem+json"


class Problem(Exception):
    """An HTTP error a step raises: status, public detail, log outcome, headers, extras."""

    def __init__(
        self,
        status: int,
        detail: str,
        *,
        outcome: str,
        headers: dict[str, str] | None = None,
        errors: list[dict[str, str]] | None = None,
        extensions: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.extensions = extensions
        self.status = status
        self.detail = detail
        self.outcome = outcome
        self.headers = headers or {}
        self.errors = errors


def problem_response(
    status: int,
    detail: str,
    *,
    instance: str,
    correlation_id: str | None,
    headers: dict[str, str] | None = None,
    errors: list[dict[str, str]] | None = None,
    extensions: dict[str, Any] | None = None,
) -> JSONResponse:
    """The `application/problem+json` response, with the correlation id in body and header."""
    body: dict[str, Any] = {
        "type": "about:blank",
        "title": HTTPStatus(status).phrase,
        "status": status,
        "detail": detail,
        "instance": instance,
    }
    if correlation_id is not None:
        body["correlation_id"] = correlation_id
    if errors:
        body["errors"] = errors
    body.update(extensions or {})
    all_headers = dict(headers or {})
    if correlation_id is not None:
        all_headers["X-Correlation-Id"] = correlation_id
    return JSONResponse(
        body, status_code=status, media_type=PROBLEM_CONTENT_TYPE, headers=all_headers
    )


def validation_errors(error: ValidationError) -> list[dict[str, str]]:
    """Field and message only: never the rejected input (pydantic would echo it otherwise)."""
    return [
        {"field": ".".join(str(part) for part in item["loc"]) or "body", "message": item["msg"]}
        for item in error.errors(include_input=False, include_url=False, include_context=False)
    ]

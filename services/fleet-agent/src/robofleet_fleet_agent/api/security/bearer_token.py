"""Who is calling: the bearer token and the correlation id of a chat request.

Role in the architecture: the first step of `pipeline/steps.py` (`bearer_token`); `api/app.py`
reads the correlation id before any step. This module only checks the token's SHAPE (RFC 6750
b64token, bounded length); whether the token is valid is decided by the backend, which the
pipeline asks before any model call (`BackendClient.validate_token`, step 3c in
`security/access_check.py`). The service never verifies JWT signatures itself: the backend is
the only authority (ADR-0011).

Contents:
- `bearer_token`: the token of the `Authorization: Bearer` header, else 401 with a challenge.
- `correlation_id`: the caller's `X-Correlation-Id` when it is a UUID, else a new one.
- `_BEARER_TOKEN`: the accepted token shape.
"""

import re
import uuid

from fastapi import Request

from ..contract.problems import Problem

_BEARER_TOKEN = re.compile(r"^[A-Za-z0-9\-._~+/]{1,4096}=*$")


def bearer_token(request: Request) -> str:
    """The `Authorization: Bearer` token, checked for SHAPE only; else 401 with a challenge."""
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not _BEARER_TOKEN.fullmatch(token):
        raise Problem(
            401,
            "A valid bearer token is required.",
            outcome="no_token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return token


def correlation_id(request: Request) -> str:
    """The caller's `X-Correlation-Id` when it is a UUID, else a new one."""
    supplied = request.headers.get("x-correlation-id")
    if supplied:
        try:
            return str(uuid.UUID(supplied))
        except ValueError:
            pass
    return str(uuid.uuid4())

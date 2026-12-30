"""The bearer token and the correlation id of a request.

Only the SHAPE of the token is checked here. Whether it is valid is the backend's answer
(`security/access_check.py`): this service never verifies a JWT itself (ADR-0011).
"""

import re
import uuid

from fastapi import Request

from ..contract.http_errors import Problem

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

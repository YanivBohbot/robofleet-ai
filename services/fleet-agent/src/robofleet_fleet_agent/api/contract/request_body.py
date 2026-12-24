"""Read and validate a POST body: at most `MAX_BODY_BYTES`, then the route's Pydantic schema.

Step 3a of `pipeline/chat_pipeline.py`, for both POST routes. The size is checked on the declared
`Content-Length` and again while streaming (a client can lie about it), so an oversized body is
never held whole in memory: 413. Invalid JSON or fields: 422 with the field errors
(`contract/problems.py`, no rejected input echoed).
"""

from fastapi import Request
from pydantic import BaseModel, ValidationError

from .problems import Problem, validation_errors
from .schemas import MAX_BODY_BYTES


async def read_body(request: Request) -> bytes:
    """The raw body, at most `MAX_BODY_BYTES` (declared and streamed), else 413."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise Problem(413, "The request body is too large.", outcome="body_too_large")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise Problem(413, "The request body is too large.", outcome="body_too_large")
    return bytes(body)


async def parse_body[Body: BaseModel](request: Request, schema: type[Body]) -> Body:
    """Size-capped read, then schema validation (422 with the field errors)."""
    raw = await read_body(request)
    try:
        return schema.model_validate_json(raw)
    except ValidationError as error:
        raise Problem(
            422,
            "The request is invalid.",
            outcome="invalid_body",
            errors=validation_errors(error),
        ) from error

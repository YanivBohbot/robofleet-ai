"""HTTP API: `GET /health` and `POST /assistant/v1/chat` (contract in the service README).

Order of the checks for a chat request (each step runs only if the previous one passed):
1. a Bearer token is present and well-formed, else 401;
2. the per-token rate limit (key = SHA-256 of the token), else 429. Cheap, before any I/O;
3. inside the overall 30 s deadline (else 504; a client that drip-feeds its body is cut too):
   a. the body: at most 64 KiB, valid JSON, valid fields (message 1..1000 chars, history <= 10
      items of <= 4000 chars), else 413 / 422;
   b. the backend accepts the token (`GET /api/v1/robots?limit=1`), else 401 (503 if the backend
      is down). This runs before any LLM call, so anonymous callers cannot spend OpenAI credits;
   c. the per-user rate limit (key = hash of the JWT `sub`, so a fresh login does not reset
      it), else 429;
   d. the deterministic control-intent pre-check: a clear control request is refused at once,
      without the LLM (and without needing an OpenAI key);
   e. no OpenAI key configured: 503;
   f. the process-wide LLM budget (`ASSISTANT_GLOBAL_LLM_PER_MINUTE`), else 429;
   g. an agent slot (`ASSISTANT_MAX_CONCURRENT_RUNS`). A request waits for a free slot rather
      than failing at once; if none frees up before the deadline, 504. The number of waiting
      requests is bounded by uvicorn's `limit_concurrency` (`__main__`);
   h. the agent runs, with the caller's token forwarded to the tools.
Errors are `application/problem+json` and never carry internal details: the error class is
logged server-side with the correlation id. An unexpected error becomes a generic 500 here and
is not re-raised, so the server never logs its traceback.
"""

import asyncio
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Annotated, Any, Literal

import httpx
import openai
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from langchain.chat_models import BaseChatModel
from langgraph.errors import GraphRecursionError
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from .agent import build_agent, build_openai_model, run_agent
from .backend import (
    BackendAuthError,
    BackendClient,
    BackendError,
    create_http_client,
)
from .config import AssistantSettings
from .logs import correlation_id_var, get_logger
from .ratelimit import GLOBAL_KEY, RateLimiter, caller_key, retry_after_header, user_key
from .safety import is_control_request, refusal_answer
from .tools import AssistantContext

CHAT_PATH = "/assistant/v1/chat"
MAX_BODY_BYTES = 64 * 1024
OVERALL_TIMEOUT_S = 30.0
MAX_MESSAGE_CHARS = 1000
MAX_HISTORY_ITEMS = 10
MAX_HISTORY_CONTENT_CHARS = 4000
PROBLEM_CONTENT_TYPE = "application/problem+json"
# RFC 6750 b64token, bounded.
_BEARER_TOKEN = re.compile(r"^[A-Za-z0-9\-._~+/]{1,4096}=*$")

_log = get_logger("api")


class HistoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: Annotated[str, StringConstraints(max_length=MAX_HISTORY_CONTENT_CHARS)]


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: Annotated[
        str,
        StringConstraints(min_length=1, max_length=MAX_MESSAGE_CHARS, pattern=r"\S"),
    ]
    history: list[HistoryItem] = Field(default_factory=list, max_length=MAX_HISTORY_ITEMS)


class ChatResponse(BaseModel):
    answer: str
    refused: bool
    tools_used: list[str]
    correlation_id: str


class _Problem(Exception):
    def __init__(
        self,
        status: int,
        detail: str,
        *,
        outcome: str,
        headers: dict[str, str] | None = None,
        errors: list[dict[str, str]] | None = None,
    ) -> None:
        super().__init__(detail)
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
) -> JSONResponse:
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
    all_headers = dict(headers or {})
    if correlation_id is not None:
        all_headers["X-Correlation-Id"] = correlation_id
    return JSONResponse(
        body, status_code=status, media_type=PROBLEM_CONTENT_TYPE, headers=all_headers
    )


def _correlation_id(request: Request) -> str:
    supplied = request.headers.get("x-correlation-id")
    if supplied:
        try:
            return str(uuid.UUID(supplied))
        except ValueError:
            pass
    return str(uuid.uuid4())


def _bearer_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not _BEARER_TOKEN.fullmatch(token):
        raise _Problem(
            401,
            "A valid bearer token is required.",
            outcome="no_token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return token


async def _read_body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise _Problem(413, "The request body is too large.", outcome="body_too_large")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise _Problem(413, "The request body is too large.", outcome="body_too_large")
    return bytes(body)


def _validation_errors(error: ValidationError) -> list[dict[str, str]]:
    """Field and message only: never the rejected input (it is echoed by pydantic otherwise)."""
    return [
        {"field": ".".join(str(part) for part in item["loc"]) or "body", "message": item["msg"]}
        for item in error.errors(include_input=False, include_url=False, include_context=False)
    ]


@dataclass
class _Outcome:
    status: int = 500
    outcome: str = "error"
    refused: bool | None = None
    tools_used: list[str] = field(default_factory=list)
    caller: str | None = None
    error_class: str | None = None
    stage: str = "auth"
    slot_wait_ms: float | None = None


def _too_many(wait_s: float, outcome: str) -> _Problem:
    return _Problem(
        429,
        "Too many requests. Retry later.",
        outcome=outcome,
        headers={"Retry-After": retry_after_header(wait_s)},
    )


@dataclass
class AssistantService:
    settings: AssistantSettings
    backend: BackendClient
    agent: Any | None
    token_limiter: RateLimiter  # before the backend check, key = token hash
    user_limiter: RateLimiter  # after it, key = JWT `sub` hash (token hash as a fallback)
    llm_limiter: RateLimiter  # process-wide, one key, just before the LLM
    runs: asyncio.Semaphore  # agent runs at once; a request waits for a slot (inside the deadline)
    overall_timeout_s: float

    async def chat(self, request: Request, correlation_id: str, outcome: _Outcome) -> JSONResponse:
        token = _bearer_token(request)
        caller = caller_key(token)
        outcome.caller = caller[:12]
        wait_s = self.token_limiter.check(caller)
        if wait_s is not None:
            raise _too_many(wait_s, "rate_limited")

        deadline: asyncio.Timeout | None = None
        try:
            async with asyncio.timeout(self.overall_timeout_s) as deadline:
                return await self._answer(request, token, correlation_id, outcome)
        except TimeoutError as error:
            if deadline is not None and deadline.expired():
                outcome.error_class = "OverallTimeout"
                raise _Problem(
                    504, "The assistant took too long to answer.", outcome="timeout"
                ) from error
            outcome.error_class = type(error).__name__
            raise _Problem(503, "The assistant is unavailable.", outcome="unavailable") from error

    async def _answer(
        self, request: Request, token: str, correlation_id: str, outcome: _Outcome
    ) -> JSONResponse:
        outcome.stage = "body"
        raw = await _read_body(request)
        try:
            chat_request = ChatRequest.model_validate_json(raw)
        except ValidationError as error:
            raise _Problem(
                422,
                "The request is invalid.",
                outcome="invalid_body",
                errors=_validation_errors(error),
            ) from error
        message = chat_request.message

        outcome.stage = "token_check"
        try:
            await self.backend.validate_token(token=token, correlation_id=correlation_id)
        except BackendAuthError as error:
            raise _Problem(
                401,
                "The token was refused.",
                outcome="token_refused",
                headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
            ) from error
        except BackendError as error:
            outcome.error_class = type(error).__name__
            raise _Problem(
                503, "The fleet backend is unavailable.", outcome="backend_unavailable"
            ) from error

        # The backend has verified this token's signature, so its `sub` is the real user.
        wait_s = self.user_limiter.check(user_key(token))
        if wait_s is not None:
            raise _too_many(wait_s, "rate_limited_user")

        outcome.stage = "precheck"
        if is_control_request(message):
            return self._ok(
                correlation_id,
                outcome,
                answer=refusal_answer(message),
                refused=True,
                tools_used=[],
                result="refused_precheck",
            )

        if self.agent is None:
            _log.error("chat unavailable: OPENAI_API_KEY is not set")
            outcome.error_class = "MissingOpenAIKey"
            raise _Problem(503, "The assistant is unavailable.", outcome="llm_not_configured")

        # Cost ceiling for the whole process. Counted only for requests that will reach the LLM
        # (a pre-check refusal costs nothing), and before waiting for a slot.
        wait_s = self.llm_limiter.check(GLOBAL_KEY)
        if wait_s is not None:
            raise _too_many(wait_s, "rate_limited_global")

        context = AssistantContext(backend=self.backend, token=token, correlation_id=correlation_id)
        history = [(item.role, item.content) for item in chat_request.history]
        outcome.stage = "waiting_for_slot"
        queued = time.perf_counter()
        try:
            async with self.runs:
                outcome.slot_wait_ms = round((time.perf_counter() - queued) * 1000, 1)
                outcome.stage = "agent"
                result = await run_agent(
                    self.agent, message=message, history=history, context=context
                )
        except BackendAuthError as error:
            raise _Problem(
                401, "The token was refused.", outcome="token_refused_during_run"
            ) from error
        except BackendError as error:
            outcome.error_class = type(error).__name__
            raise _Problem(
                503, "The fleet backend is unavailable.", outcome="backend_unavailable"
            ) from error
        except (openai.OpenAIError, httpx.HTTPError, GraphRecursionError) as error:
            outcome.error_class = type(error).__name__
            raise _Problem(
                503, "The assistant is unavailable.", outcome="llm_unavailable"
            ) from error

        if result.refused:
            kind = "refused_model"
        elif result.complete:
            kind = "answered"
        else:
            kind = "incomplete"
        return self._ok(
            correlation_id,
            outcome,
            answer=result.answer,
            refused=result.refused,
            tools_used=result.tools_used,
            result=kind,
        )

    @staticmethod
    def _ok(
        correlation_id: str,
        outcome: _Outcome,
        *,
        answer: str,
        refused: bool,
        tools_used: list[str],
        result: str,
    ) -> JSONResponse:
        outcome.status = 200
        outcome.outcome = result
        outcome.refused = refused
        outcome.tools_used = tools_used
        body = ChatResponse(
            answer=answer, refused=refused, tools_used=tools_used, correlation_id=correlation_id
        )
        return JSONResponse(body.model_dump(), headers={"X-Correlation-Id": correlation_id})


ModelFactory = Callable[[], BaseChatModel]


def create_app(
    settings: AssistantSettings,
    *,
    model_factory: ModelFactory | None = None,
    backend_transport: httpx.AsyncBaseTransport | None = None,
    overall_timeout_s: float = OVERALL_TIMEOUT_S,
    clock: Callable[[], float] = time.monotonic,
) -> FastAPI:
    """Build the app. Tests inject a fake model and an `httpx.MockTransport` for the backend."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        http = create_http_client(settings.assistant_backend_url, backend_transport)
        agent: Any | None = None
        if model_factory is not None:
            agent = build_agent(model_factory())
        else:
            api_key = settings.openai_api_key_value()
            if api_key:
                agent = build_agent(build_openai_model(api_key, settings.openai_model))
            else:
                _log.warning("OPENAI_API_KEY is not set: chat requests will answer 503")
        per_caller = settings.assistant_rate_limit_per_minute
        app.state.service = AssistantService(
            settings=settings,
            backend=BackendClient(http),
            agent=agent,
            token_limiter=RateLimiter(per_caller, clock=clock),
            user_limiter=RateLimiter(per_caller, clock=clock),
            llm_limiter=RateLimiter(settings.assistant_global_llm_per_minute, clock=clock),
            # Created here, inside the server's event loop.
            runs=asyncio.Semaphore(settings.assistant_max_concurrent_runs),
            overall_timeout_s=overall_timeout_s,
        )
        _log.info(
            "assistant ready",
            extra={
                "fields": {
                    "backend_url": settings.assistant_backend_url,
                    "model": settings.openai_model,
                    "llm_configured": agent is not None,
                    "rate_limit_per_minute": per_caller,
                    "global_llm_per_minute": settings.assistant_global_llm_per_minute,
                    "max_concurrent_runs": settings.assistant_max_concurrent_runs,
                }
            },
        )
        try:
            yield
        finally:
            await http.aclose()

    app = FastAPI(
        title="RoboFleet AI assistant",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post(CHAT_PATH)
    async def chat(request: Request) -> Response:
        correlation_id = _correlation_id(request)
        reset_token = correlation_id_var.set(correlation_id)
        started = time.perf_counter()
        outcome = _Outcome()
        service: AssistantService = request.app.state.service
        try:
            return await service.chat(request, correlation_id, outcome)
        except _Problem as error:
            outcome.status = error.status
            outcome.outcome = error.outcome
            return problem_response(
                error.status,
                error.detail,
                instance=CHAT_PATH,
                correlation_id=correlation_id,
                headers=error.headers,
                errors=error.errors,
            )
        except Exception as error:
            # Answered here, not re-raised: Starlette's ServerErrorMiddleware would re-raise it
            # to uvicorn, which logs the traceback (and the exception message, which can carry
            # request data). The class name and the stage are enough to find the code path.
            outcome.status = 500
            outcome.outcome = "error"
            outcome.error_class = type(error).__name__
            return problem_response(
                500, "Internal error.", instance=CHAT_PATH, correlation_id=correlation_id
            )
        finally:
            _log.info(
                "chat request",
                extra={
                    "fields": {
                        "status": outcome.status,
                        "outcome": outcome.outcome,
                        "refused": outcome.refused,
                        "tools_used": outcome.tools_used,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                        "stage": outcome.stage,
                        "slot_wait_ms": outcome.slot_wait_ms,
                        "caller": outcome.caller,
                        "error_class": outcome.error_class,
                    }
                },
            )
            correlation_id_var.reset(reset_token)

    @app.exception_handler(StarletteHTTPException)
    async def http_problem(request: Request, error: StarletteHTTPException) -> JSONResponse:
        detail = error.detail if error.status_code < 500 and isinstance(error.detail, str) else ""
        return problem_response(
            error.status_code,
            detail or HTTPStatus(error.status_code).phrase,
            instance=request.url.path,
            correlation_id=None,
            headers=dict(error.headers or {}),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_problem(request: Request, error: RequestValidationError) -> JSONResponse:
        return problem_response(
            422, "The request is invalid.", instance=request.url.path, correlation_id=None
        )

    @app.exception_handler(Exception)
    async def unexpected_problem(request: Request, error: Exception) -> JSONResponse:
        _log.error(
            "unexpected error",
            extra={"fields": {"path": request.url.path, "error_class": type(error).__name__}},
        )
        return problem_response(
            500,
            "Internal error.",
            instance=request.url.path,
            correlation_id=correlation_id_var.get(),
        )

    return app

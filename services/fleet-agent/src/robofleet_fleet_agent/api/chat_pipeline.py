"""The path of one chat request, step by step (each step runs only if the previous one passed).

Role in the architecture: the orchestration between HTTP and the agent. `api/routes.py` calls
`ChatPipeline.chat()`; this file decides the order of the checks, which is what keeps the service
cheap and safe:

1. a Bearer token of a valid shape, else 401 (`api/auth.py`);
2. the per-token rate limit, else 429 (cheap, before any I/O);
3. inside the overall 30 s deadline (else 504):
   a. the body: at most 64 KiB, valid JSON and fields, else 413 / 422 (`api/schemas.py`);
   b. a token the backend accepted less than `FLEET_AGENT_TOKEN_CACHE_TTL_S` seconds ago (and
      before its JWT `exp`; a SHA-256 hash in `api/token_cache.py`) skips b' and c. This delays a
      lockout through the shared pre-auth bucket below by up to one TTL, it does not prevent it
      (loopback-only binding is the mitigation, ADR-0017). Any other token goes through b' and c:
   b'. the process-wide PRE-AUTH limit on backend token checks (`FLEET_AGENT_PREAUTH_PER_MINUTE`),
      else 429. Step 2 is keyed on a token nobody has verified yet, so made-up tokens each get a
      fresh bucket; this one shared bucket caps what they can make the backend do;
   c. the backend accepts the token (`GET /api/v1/robots?limit=1`), else 401 (403 if the token
      is valid but its role is refused, 503 if the backend is down). This runs before any model
      call, so anonymous callers cannot spend Bedrock money. Only an accepted token is cached
      (unless a run discarded it while this check was in flight); one a tool later sees refused
      (401 during the run) is removed from the cache, even if the run then fails another way;
   d. the per-user rate limit (JWT `sub`), else 429;
   e. GUARDRAIL: the deterministic control pre-check (`guardrails/refusal.py`). A clear control
      request is refused here, without the model. Control requests found in the client-supplied
      history are dropped (with the reply that follows them) before the model sees it. With the
      server-side MEMORY on (ADR-0019) the client history is ignored altogether: the agent gets
      the caller's remembered conversation (`memory/`), keyed by the JWT `sub` of the token the
      backend accepted in step c, and the caller's runs take turns (a per-user lock);
   f. no AWS credentials found at startup: 503;
   g. the process-wide model budget, else 429;
   h. an agent slot (`FLEET_AGENT_MAX_CONCURRENT_RUNS`): the request waits for one, within the
      deadline;
   i. the AGENT runs (`agents/fleet_assistant.py`) with the caller's token in the per-request
      context, its hooks, tools and limits, and returns the structured answer.
"""

import asyncio
import time
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass, field

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from strands.models import Model
from strands.session import SnapshotSessionManager
from strands.types.exceptions import (
    ContextWindowOverflowException,
    EventLoopException,
    MaxTokensReachedException,
    ModelThrottledException,
    SnapshotException,
    StorageError,
    StructuredOutputException,
)
from strands.types.tools import AgentTool

from ..agents.fleet_assistant import AgentDeadlineExceededError, run_fleet_agent
from ..config.json_logs import get_logger
from ..context.conversation import HistoryRole
from ..context.request_context import FleetRequest
from ..guardrails.fixed_answers import refusal_answer
from ..guardrails.refusal import drop_control_turns, is_control_request
from ..memory.conversation_memory import ConversationMemory
from ..tools.api.backend_client import (
    BackendAuthError,
    BackendClient,
    BackendError,
    BackendForbiddenError,
)
from ..tools.sql.maintenance_store import MaintenanceStore
from ..tools.streaming.kafka_reader import TelemetrySource
from .auth import bearer_token
from .problems import Problem, validation_errors
from .rate_limit import (
    GLOBAL_KEY,
    RateLimiter,
    caller_key,
    jwt_expiry,
    jwt_subject,
    retry_after_header,
    user_key,
)
from .schemas import MAX_BODY_BYTES, ChatRequest, ChatResponse
from .token_cache import VerifiedTokenCache

OVERALL_TIMEOUT_S = 30.0
# The agent's own deadline ends this much before the overall one, so a cancelled run still has
# time to return cleanly (504) instead of being cut by the outer timeout.
AGENT_DEADLINE_MARGIN_S = 2.0
MODEL_ERRORS = (
    ModelThrottledException,
    EventLoopException,
    StructuredOutputException,
    ContextWindowOverflowException,
    MaxTokensReachedException,
    BotoCoreError,
    ClientError,
)

# RFC 6750 section 3: a 401 tells the client which scheme to use, and why the token failed.
INVALID_TOKEN_CHALLENGE = {"WWW-Authenticate": 'Bearer error="invalid_token"'}

_log = get_logger("chat")


@dataclass
class Outcome:
    """What the request log line reports (never the message, the answer or the token)."""

    status: int = 500
    outcome: str = "error"
    refused: bool | None = None
    tools_used: list[str] = field(default_factory=list)
    caller: str | None = None
    error_class: str | None = None
    stage: str = "auth"
    slot_wait_ms: float | None = None
    stop_reason: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    memory: bool | None = None  # True when the run used the server-side memory


def _too_many(wait_s: float, outcome: str) -> Problem:
    return Problem(
        429,
        "Too many requests. Retry later.",
        outcome=outcome,
        headers={"Retry-After": retry_after_header(wait_s)},
    )


async def _read_body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise Problem(413, "The request body is too large.", outcome="body_too_large")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise Problem(413, "The request body is too large.", outcome="body_too_large")
    return bytes(body)


@dataclass
class ChatPipeline:
    backend: BackendClient
    model: Model | None  # None when no AWS credentials were found at startup
    maintenance: MaintenanceStore | None
    telemetry: TelemetrySource
    token_limiter: RateLimiter  # before the backend check, key = token hash
    preauth_limiter: RateLimiter  # process-wide, one key, just before the backend token check
    user_limiter: RateLimiter  # after it, key = JWT `sub` hash
    llm_limiter: RateLimiter  # process-wide, one key, just before the model
    runs: asyncio.Semaphore  # agent runs at once; a request waits for a slot
    verified_tokens: VerifiedTokenCache  # hashes of tokens the backend accepted recently
    memory: ConversationMemory | None = None  # None: no server-side memory (client history)
    mcp_tools: tuple[AgentTool, ...] = ()  # listed by the app's MCP client (ADR-0019)
    overall_timeout_s: float = OVERALL_TIMEOUT_S

    async def chat(self, request: Request, correlation_id: str, outcome: Outcome) -> JSONResponse:
        token = bearer_token(request)
        caller = caller_key(token)
        outcome.caller = caller[:12]
        wait_s = self.token_limiter.check(caller)
        if wait_s is not None:
            raise _too_many(wait_s, "rate_limited")

        started = time.monotonic()
        deadline: asyncio.Timeout | None = None
        try:
            async with asyncio.timeout(self.overall_timeout_s) as deadline:
                return await self._answer(request, token, caller, correlation_id, outcome, started)
        except TimeoutError as error:
            if deadline is not None and deadline.expired():
                outcome.error_class = "OverallTimeout"
                raise Problem(
                    504, "The assistant took too long to answer.", outcome="timeout"
                ) from error
            outcome.error_class = type(error).__name__
            raise Problem(503, "The assistant is unavailable.", outcome="unavailable") from error

    async def _answer(
        self,
        request: Request,
        token: str,
        caller: str,
        correlation_id: str,
        outcome: Outcome,
        started: float,
    ) -> JSONResponse:
        outcome.stage = "body"
        raw = await _read_body(request)
        try:
            chat_request = ChatRequest.model_validate_json(raw)
        except ValidationError as error:
            raise Problem(
                422,
                "The request is invalid.",
                outcome="invalid_body",
                errors=validation_errors(error),
            ) from error
        message = chat_request.message

        await self._authenticate(token, caller, correlation_id, outcome)

        outcome.stage = "guardrail"
        if is_control_request(message):
            return _ok(
                correlation_id,
                outcome,
                ChatResponse(
                    answer=refusal_answer(message),
                    refused=True,
                    tools_used=[],
                    correlation_id=correlation_id,
                ),
                result="refused_precheck",
            )

        if self.model is None:
            _log.error("chat unavailable: no AWS credentials were found at startup")
            outcome.error_class = "NoAwsCredentials"
            raise Problem(503, "The assistant is unavailable.", outcome="llm_not_configured")

        # Cost ceiling of the process; a pre-check refusal costs nothing and is not counted.
        wait_s = self.llm_limiter.check(GLOBAL_KEY)
        if wait_s is not None:
            raise _too_many(wait_s, "rate_limited_global")

        fleet_request = FleetRequest(
            backend=self.backend,
            token=token,
            correlation_id=correlation_id,
            maintenance=self.maintenance,
            telemetry=self.telemetry,
        )
        history, session_manager, user_lock = self._conversation(chat_request, token)
        outcome.memory = session_manager is not None
        outcome.stage = "waiting_for_slot"
        queued = time.perf_counter()
        try:
            async with user_lock, self.runs:
                outcome.slot_wait_ms = round((time.perf_counter() - queued) * 1000, 1)
                outcome.stage = "agent"
                remaining_s = self.overall_timeout_s - (time.monotonic() - started)
                result = await run_fleet_agent(
                    self.model,
                    message=message,
                    history=history,
                    request=fleet_request,
                    deadline_s=max(remaining_s - AGENT_DEADLINE_MARGIN_S, 0.1),
                    session_manager=session_manager,
                    mcp_tools=self.mcp_tools,
                )
        except BackendAuthError as error:
            raise Problem(
                401,
                "The token was refused.",
                outcome="token_refused_during_run",
                headers=INVALID_TOKEN_CHALLENGE,
            ) from error
        except BackendError as error:
            outcome.error_class = type(error).__name__
            raise Problem(
                503, "The fleet backend is unavailable.", outcome="backend_unavailable"
            ) from error
        except (StorageError, SnapshotException) as error:
            # The memory could not be read (while the agent was built) or saved (after the run).
            # An unreadable snapshot at restore is already reset in `agents/fleet_assistant.py`;
            # what reaches here is a storage failure, or a snapshot that could not be written.
            outcome.error_class = type(error).__name__
            raise Problem(
                503, "The assistant's memory is unavailable.", outcome="memory_unavailable"
            ) from error
        except AgentDeadlineExceededError as error:
            outcome.error_class = "AgentDeadline"
            raise Problem(
                504, "The assistant took too long to answer.", outcome="timeout"
            ) from error
        except MODEL_ERRORS as error:
            outcome.error_class = type(error).__name__
            raise Problem(
                503, "The assistant is unavailable.", outcome="llm_unavailable"
            ) from error
        finally:
            # A tool saw the token refused (revoked or expired since it was cached): forget it,
            # whatever ended the run afterwards (a model error, the deadline, a cancellation).
            if isinstance(fleet_request.failure, BackendAuthError):
                self.verified_tokens.discard(caller)

        outcome.stop_reason = result.stop_reason
        outcome.input_tokens = result.input_tokens
        outcome.output_tokens = result.output_tokens
        if result.refused:
            kind = "refused_model"
        elif result.complete:
            kind = "answered"
        else:
            kind = "incomplete"
        return _ok(
            correlation_id,
            outcome,
            ChatResponse(
                answer=result.answer,
                refused=result.refused,
                tools_used=result.tools_used,
                correlation_id=correlation_id,
            ),
            result=kind,
        )

    def _conversation(
        self, chat_request: ChatRequest, token: str
    ) -> tuple[
        list[tuple[HistoryRole, str]],
        SnapshotSessionManager | None,
        AbstractAsyncContextManager[None],
    ]:
        """The history to send, the memory session (or None) and the per-user lock to hold."""
        if self.memory is None:
            # Client-supplied: a forged control request (or a forged "done" reply) never reaches
            # the model.
            history = drop_control_turns(
                [(item.role, item.content) for item in chat_request.history]
            )
            return history, None, nullcontext()
        # Memory on: the client history is ignored (it could be forged), whatever happens next.
        subject = jwt_subject(token)
        if subject is None:
            # No `sub` to key a memory on (the backend's tokens always have one): no history.
            return [], None, nullcontext()
        return [], self.memory.session_manager(subject), self.memory.hold(subject)

    async def _authenticate(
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
            raise _too_many(wait_s, "rate_limited_user")

    async def _check_token(
        self, token: str, caller: str, correlation_id: str, outcome: Outcome
    ) -> None:
        """Steps b' and c: the shared pre-auth bucket, then the backend's verdict on the token."""
        wait_s = self.preauth_limiter.check(GLOBAL_KEY)
        if wait_s is not None:
            raise _too_many(wait_s, "rate_limited_preauth")
        # Taken before the request leaves: a discard that happens while it is in flight wins.
        ticket = self.verified_tokens.start_check()
        try:
            await self.backend.validate_token(token=token, correlation_id=correlation_id)
        except BackendAuthError as error:
            raise Problem(
                401,
                "The token was refused.",
                outcome="token_refused",
                headers=INVALID_TOKEN_CHALLENGE,
            ) from error
        except BackendForbiddenError as error:
            # A valid token whose role the backend refuses: not a bad token, so 403, not 401.
            raise Problem(
                403, "This account may not use the assistant.", outcome="token_forbidden"
            ) from error
        except BackendError as error:
            outcome.error_class = type(error).__name__
            raise Problem(
                503, "The fleet backend is unavailable.", outcome="backend_unavailable"
            ) from error
        # Never trusted past the token's own `exp` (the backend has just accepted these bytes).
        self.verified_tokens.add(caller, ticket=ticket, expires_at_epoch_s=jwt_expiry(token))


def _ok(correlation_id: str, outcome: Outcome, body: ChatResponse, *, result: str) -> JSONResponse:
    outcome.status = 200
    outcome.outcome = result
    outcome.refused = body.refused
    outcome.tools_used = body.tools_used
    return JSONResponse(body.model_dump(), headers={"X-Correlation-Id": correlation_id})

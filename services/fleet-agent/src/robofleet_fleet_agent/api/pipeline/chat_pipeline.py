"""The path of one request, step by step: `ChatPipeline` and the steps all routes share.

`api/app.py` calls `ChatPipeline.chat()` (`pipeline/chat.py`; the streaming route too) or
`decide()` (`pipeline/approval.py`). This file keeps the ORDER of the checks, which is what keeps
the service cheap and safe: the cheap checks first, the backend before any model call, the agent
last. The numbered steps (1, 2, 3a to 3i) and their owners: `ARCHITECTURE.md`, section 4.1.

- Step 3 runs inside one overall deadline (`OVERALL_TIMEOUT_S`, else 504); the agent's own
  deadline ends `AGENT_DEADLINE_MARGIN_S` earlier, so a run stops cleanly before the hard one.
- `run_with_limits` also forgets a token a tool saw refused (`security/token_cache.py`).
"""

import asyncio
import functools
import threading
import time
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from strands.models import Model
from strands.types.tools import AgentTool

from ...agents.answer import AgentAnswer
from ...agents.run_agent import StreamEventHandler
from ...config.json_logs import get_logger
from ...context.request_context import FleetRequest
from ...memory.conversation_memory import ConversationMemory
from ...memory.session_ids import user_hash
from ...tools.backend.backend_client import BackendAuthError, BackendClient
from ...tools.kafka.kafka_reader import TelemetrySource
from ...tools.mcp.server import McpServer
from ...tools.sql.maintenance_store import MaintenanceStore
from ...tools.sql.work_order_store import WorkOrderStore
from ..contract.error_mapping import AGENT_RUN_ERRORS, agent_run_problem, too_many
from ..contract.problems import Problem
from ..contract.responses import Outcome
from ..security.access_check import AccessCheck
from ..security.bearer_token import bearer_token
from ..security.rate_limits import GLOBAL_KEY, RateLimiter, caller_key, jwt_subject
from ..security.token_cache import VerifiedTokenCache

# Each route's own steps (aliased so they do not read like the `chat` / `decide` methods below).
from . import approval as approval_route
from . import chat as chat_route

OVERALL_TIMEOUT_S = 30.0
# The agent's own deadline ends this much before the overall one, so a cancelled run still has
# time to return cleanly (504) instead of being cut by the outer timeout.
AGENT_DEADLINE_MARGIN_S = 2.0

_log = get_logger("chat")


@dataclass(frozen=True)
class Call:
    """One request once steps 1 and 2 passed: what every later step needs to know about it."""

    token: str
    caller: str  # hash of the token (`caller_key`)
    correlation_id: str
    outcome: Outcome  # mutable: the steps fill the log record
    started: float  # `time.monotonic()` when the overall deadline started


@dataclass
class ChatPipeline:
    """The long-lived objects every request uses, and the steps both routes share."""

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
    mcp_tools: tuple[AgentTool, ...] = ()  # listed when the MCP server started (ADR-0019)
    mcp_server: McpServer | None = None  # restarted when a tool call finds it dead
    work_orders: WorkOrderStore | None = None  # None: no maintenance proposals (ADR-0020)
    overall_timeout_s: float = OVERALL_TIMEOUT_S
    access: AccessCheck = field(init=False, repr=False)  # steps 3b to 3d, the approver check

    def __post_init__(self) -> None:
        """Build the backend checks (`AccessCheck`) from the same limiters and token cache."""
        self.access = AccessCheck(
            backend=self.backend,
            preauth_limiter=self.preauth_limiter,
            user_limiter=self.user_limiter,
            verified_tokens=self.verified_tokens,
        )

    async def chat(
        self,
        request: Request,
        correlation_id: str,
        outcome: Outcome,
        *,
        on_event: StreamEventHandler | None = None,
        cancel_signal: threading.Event | None = None,
        on_tools: Callable[[frozenset[str]], None] | None = None,
    ) -> JSONResponse:
        """`POST /assistant/v1/chat` (`pipeline/chat.py`); also `.../chat/stream`, which passes
        `on_event`, `cancel_signal` and `on_tools` (`pipeline/chat_stream.py`)."""
        answer = functools.partial(
            chat_route.answer, on_event=on_event, cancel_signal=cancel_signal, on_tools=on_tools
        )
        return await self._guarded(request, correlation_id, outcome, answer)

    async def decide(self, request: Request, correlation_id: str, outcome: Outcome) -> JSONResponse:
        """`POST /assistant/v1/chat/approve` (`pipeline/approval.py`, ADR-0020)."""
        return await self._guarded(request, correlation_id, outcome, approval_route.decide)

    async def _guarded(
        self,
        request: Request,
        correlation_id: str,
        outcome: Outcome,
        handler: Callable[["ChatPipeline", Request, Call], Awaitable[JSONResponse]],
    ) -> JSONResponse:
        """Steps 1 to 3 shared by both routes: token shape, per-token limit, overall deadline."""
        token = bearer_token(request)
        caller = caller_key(token)
        outcome.caller = caller[:12]
        wait_s = self.token_limiter.check(caller)
        if wait_s is not None:
            raise too_many(wait_s, "rate_limited")

        started = time.monotonic()
        call = Call(token, caller, correlation_id, outcome, started)
        deadline: asyncio.Timeout | None = None
        try:
            async with asyncio.timeout(self.overall_timeout_s) as deadline:
                return await handler(self, request, call)
        except TimeoutError as error:
            if deadline is not None and deadline.expired():
                outcome.error_class = "OverallTimeout"
                raise Problem(
                    504, "The assistant took too long to answer.", outcome="timeout"
                ) from error
            outcome.error_class = type(error).__name__
            raise Problem(503, "The assistant is unavailable.", outcome="unavailable") from error

    def model_within_budget(self, outcome: Outcome, *, log_missing: bool) -> Model:
        """Steps f and g: the model exists (AWS credentials), then the process-wide budget."""
        model = self.model
        if model is None:
            if log_missing:
                _log.error("chat unavailable: no AWS credentials were found at startup")
            outcome.error_class = "NoAwsCredentials"
            raise Problem(503, "The assistant is unavailable.", outcome="llm_not_configured")
        wait_s = self.llm_limiter.check(GLOBAL_KEY)
        if wait_s is not None:
            raise too_many(wait_s, "rate_limited_global")
        return model

    def new_fleet_request(self, token: str, correlation_id: str) -> FleetRequest:
        """The per-request context the tools read: the token, the data sources, the user hash."""
        subject = jwt_subject(token)
        return FleetRequest(
            backend=self.backend,
            token=token,
            correlation_id=correlation_id,
            maintenance=self.maintenance,
            telemetry=self.telemetry,
            work_orders=self.work_orders,
            mcp_server=self.mcp_server,
            user_hash=None if subject is None else user_hash(subject),
        )

    async def run_with_limits(
        self,
        run: Callable[[float], Awaitable[AgentAnswer]],
        fleet_request: FleetRequest,
        user_lock: AbstractAsyncContextManager[None],
        call: Call,
    ) -> AgentAnswer:
        """Steps h and i: wait for the user's turn and a slot, run, map the errors."""
        outcome = call.outcome
        outcome.stage = "waiting_for_slot"
        queued = time.perf_counter()
        try:
            async with user_lock, self.runs:
                outcome.slot_wait_ms = round((time.perf_counter() - queued) * 1000, 1)
                outcome.stage = "agent"
                remaining_s = self.overall_timeout_s - (time.monotonic() - call.started)
                return await run(max(remaining_s - AGENT_DEADLINE_MARGIN_S, 0.1))
        except AGENT_RUN_ERRORS as error:
            raise agent_run_problem(error, outcome) from error
        finally:
            # A tool saw the token refused (revoked or expired since it was cached): forget it,
            # whatever ended the run afterwards (a model error, the deadline, a cancellation).
            if isinstance(fleet_request.failure, BackendAuthError):
                self.verified_tokens.discard(call.caller)


# What `api/app.py` `_serve` runs: `ChatPipeline.chat`, `ChatPipeline.decide`, or the streaming
# route's `LiveRun.step` (`pipeline/chat_stream.py`).
PipelineStep = Callable[[ChatPipeline, Request, str, Outcome], Awaitable[Response]]

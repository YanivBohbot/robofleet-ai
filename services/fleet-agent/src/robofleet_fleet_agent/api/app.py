"""The FastAPI app: `GET /health`, `POST /assistant/v1/chat`, `.../chat/stream`, `.../approve`.

Role in the architecture: the HTTP entry point (contract in the README), served by `main.py`.
`create_app()` wires the long-lived objects once (in the app lifespan): the backend HTTP client,
the shared Bedrock model, the SQL and Kafka data sources, the conversation memory and the MongoDB
MCP client with its tools (both ADR-0019), the INSERT-only work-order store of the maintenance
copilot (ADR-0020), the rate limiters, the cache of recently accepted token hashes and the agent
slots. Each request then goes through `pipeline/steps.py` (the step order is in
`api/__init__.py`). Tests call `create_app()` with fakes (a scripted model, an
`httpx.MockTransport` backend, in-memory data sources, no MCP source), so no test needs the
network or AWS.

Every POST route goes through `_serve` and writes ONE log line per request: status, outcome,
refused, tool names, stop reason, token usage, the approval decision, duration, stage, a
12-character caller hash and the error class. Never the message, the answer or the token. An
unexpected error becomes a generic 500 here (not re-raised, so uvicorn never logs its traceback,
which could echo request data). The streaming route runs `_serve` in a background task
(`pipeline/chat_stream.py`), so its log line is written when the run ends, with the status and
problem the JSON route would have had (the `final` event carries the same).

Contents:
- `CHAT_PATH`, `CHAT_STREAM_PATH`, `APPROVE_PATH`: the three POST paths.
- `ModelFactory`: the model factory tests inject (a scripted model, or None).
- `_production_model`: the Bedrock model, or None when no AWS credentials are found (503).
- `create_app`: builds the app. Inside it:
  - `lifespan`: creates the long-lived objects and the `ChatPipeline`, closes them at shutdown;
  - `health`, `chat`, `chat_stream`, `approve`: the four routes;
  - `_serve`: the correlation id, a `Problem` turned into problem details, the generic 500,
    the one log line;
  - `http_problem`, `validation_problem`, `unexpected_problem`: FastAPI's own errors (404,
    405, 422, 500) answered as problem details too.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from http import HTTPStatus

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
from strands.models import Model
from strands.tools.mcp import MCPClient

from ..config.json_logs import correlation_id_var, get_logger
from ..config.settings import FleetAgentSettings
from ..memory.conversation_memory import ConversationMemory
from ..models.bedrock import aws_credentials_available, build_bedrock_model
from ..tools.api.backend_client import BackendClient, create_http_client
from ..tools.mcp.mongodb import mongodb_client, start_mcp_tools, stop_mcp_client
from ..tools.registry import allowed_tool_names
from ..tools.sql.maintenance_store import MaintenanceStore, PostgresMaintenanceStore
from ..tools.sql.work_order_store import PostgresWorkOrderStore, WorkOrderStore
from ..tools.streaming.kafka_reader import KafkaTelemetryReader, TelemetrySource
from .contract.problems import Problem, problem_response
from .contract.responses import Outcome
from .pipeline.chat_stream import StreamRuns, drain_streams, stream_chat
from .pipeline.steps import OVERALL_TIMEOUT_S, ChatPipeline, PipelineStep
from .security.bearer_token import correlation_id as read_correlation_id
from .security.rate_limits import RateLimiter
from .security.token_cache import VerifiedTokenCache

CHAT_PATH = "/assistant/v1/chat"
CHAT_STREAM_PATH = "/assistant/v1/chat/stream"
APPROVE_PATH = "/assistant/v1/chat/approve"
_LOG_MESSAGES = {CHAT_PATH: "chat request", CHAT_STREAM_PATH: "chat stream request"}
ModelFactory = Callable[[], Model | None]  # tests return a scripted model, or None

_log = get_logger("api")


def _production_model(settings: FleetAgentSettings) -> Model | None:
    """The shared Bedrock model, or None (chat answers 503) when no AWS credentials are found."""
    if not aws_credentials_available():
        _log.warning("no AWS credentials found: chat requests will answer 503")
        return None
    return build_bedrock_model(settings)


def create_app(
    settings: FleetAgentSettings,
    *,
    model_factory: ModelFactory | None = None,
    backend_transport: httpx.AsyncBaseTransport | None = None,
    maintenance: MaintenanceStore | None = None,
    telemetry: TelemetrySource | None = None,
    mcp_client: MCPClient | None = None,
    work_orders: WorkOrderStore | None = None,
    overall_timeout_s: float = OVERALL_TIMEOUT_S,
    clock: Callable[[], float] = time.monotonic,
) -> FastAPI:
    """Build the app. Production passes only `settings`; tests inject the other arguments."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        """Create the long-lived objects and the `ChatPipeline`; close them at shutdown."""
        http = create_http_client(settings.backend_url, backend_transport)
        model = model_factory() if model_factory is not None else _production_model(settings)
        database_url = settings.database_url_value()
        store = maintenance
        if store is None and database_url is not None:
            store = PostgresMaintenanceStore(database_url)
        memory = ConversationMemory(settings.memory_dir) if settings.memory_enabled else None
        orders = work_orders
        work_order_url = settings.work_order_database_url_value()
        if orders is None and work_order_url is not None:
            orders = PostgresWorkOrderStore(work_order_url)
        mongo_url = settings.mongo_mcp_url_value()
        client = mcp_client
        if client is None and mongo_url is not None:
            client = mongodb_client(mongo_url)
        mcp_tools = () if client is None else tuple(await start_mcp_tools(client))
        per_caller = settings.rate_limit_per_minute
        app.state.pipeline = ChatPipeline(
            backend=BackendClient(http),
            model=model,
            maintenance=store,
            telemetry=telemetry or KafkaTelemetryReader(settings.kafka_bootstrap_servers),
            token_limiter=RateLimiter(per_caller, clock=clock),
            preauth_limiter=RateLimiter(settings.preauth_per_minute, clock=clock),
            user_limiter=RateLimiter(per_caller, clock=clock),
            llm_limiter=RateLimiter(settings.global_llm_per_minute, clock=clock),
            runs=asyncio.Semaphore(settings.max_concurrent_runs),  # inside the server's loop
            verified_tokens=VerifiedTokenCache(settings.token_cache_ttl_s, clock=clock),
            memory=memory,
            mcp_tools=mcp_tools,
            work_orders=orders,
            overall_timeout_s=overall_timeout_s,
        )
        _log.info(
            "fleet agent ready",
            extra={
                "fields": {
                    "backend_url": settings.backend_url,
                    "model": settings.bedrock_model_id,
                    "region": settings.aws_region,
                    "llm_configured": model is not None,
                    "maintenance_history_configured": store is not None,
                    "memory_configured": memory is not None,
                    # Proposals need both: the memory keeps the pending interrupt (ADR-0020).
                    "maintenance_proposals_configured": orders is not None and memory is not None,
                    # The proposal tool is offered only when it can be resumed.
                    "tools": sorted(
                        allowed_tool_names(
                            mcp_tools, propose=orders is not None and memory is not None
                        )
                    ),
                    "kafka_bootstrap_servers": settings.kafka_bootstrap_servers,
                    "rate_limit_per_minute": per_caller,
                    "preauth_per_minute": settings.preauth_per_minute,
                    "token_cache_ttl_s": settings.token_cache_ttl_s,
                    "global_llm_per_minute": settings.global_llm_per_minute,
                    "max_concurrent_runs": settings.max_concurrent_runs,
                }
            },
        )
        try:
            yield
        finally:
            # The running streamed runs still use the clients below: stop them first.
            await drain_streams(app.state.stream_tasks)
            if mcp_tools and client is not None:
                await stop_mcp_client(client)
            await http.aclose()

    app = FastAPI(
        title="RoboFleet AI fleet agent",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    stream_runs: StreamRuns = {}  # the running streamed runs (`pipeline/chat_stream.py`)
    app.state.stream_tasks = stream_runs

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    async def _serve(request: Request, path: str, step: PipelineStep) -> Response:
        """Run one POST route: correlation id, the pipeline step, problem details, the log line."""
        correlation_id = read_correlation_id(request)
        reset_token = correlation_id_var.set(correlation_id)
        started = time.perf_counter()
        outcome = Outcome()
        pipeline: ChatPipeline = request.app.state.pipeline
        try:
            return await step(pipeline, request, correlation_id, outcome)
        except Problem as error:
            outcome.status = error.status
            outcome.outcome = error.outcome
            return problem_response(
                error.status,
                error.detail,
                instance=path,
                correlation_id=correlation_id,
                headers=error.headers,
                errors=error.errors,
                extensions=error.extensions,
            )
        except Exception as error:
            outcome.status = 500
            outcome.outcome = "error"
            outcome.error_class = type(error).__name__
            return problem_response(
                500, "Internal error.", instance=path, correlation_id=correlation_id
            )
        finally:
            _log.info(
                _LOG_MESSAGES.get(path, "approval request"),
                extra={
                    "fields": {
                        "status": outcome.status,
                        "outcome": outcome.outcome,
                        "refused": outcome.refused,
                        "tools_used": outcome.tools_used,
                        "stop_reason": outcome.stop_reason,
                        "input_tokens": outcome.input_tokens,
                        "output_tokens": outcome.output_tokens,
                        "cache_read_tokens": outcome.cache_read_tokens,
                        "cache_write_tokens": outcome.cache_write_tokens,
                        "memory": outcome.memory,
                        "decision": outcome.decision,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                        "stage": outcome.stage,
                        "slot_wait_ms": outcome.slot_wait_ms,
                        "caller": outcome.caller,
                        "error_class": outcome.error_class,
                    }
                },
            )
            correlation_id_var.reset(reset_token)

    @app.post(CHAT_PATH)
    async def chat(request: Request) -> Response:
        return await _serve(request, CHAT_PATH, ChatPipeline.chat)

    @app.post(CHAT_STREAM_PATH)
    async def chat_stream(request: Request) -> Response:
        """Same checks as `chat`, then Server-Sent Events (`pipeline/chat_stream.py`)."""
        return await stream_chat(
            request,
            lambda step: _serve(request, CHAT_STREAM_PATH, step),
            instance=CHAT_STREAM_PATH,
        )

    @app.post(APPROVE_PATH)
    async def approve(request: Request) -> Response:
        return await _serve(request, APPROVE_PATH, ChatPipeline.decide)

    @app.exception_handler(StarletteHTTPException)
    async def http_problem(request: Request, error: StarletteHTTPException) -> JSONResponse:
        """Starlette's HTTP errors (404, 405...) as problem details; a 5xx detail is hidden."""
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
        """FastAPI's request validation error as a generic 422 (no rejected input echoed)."""
        return problem_response(
            422, "The request is invalid.", instance=request.url.path, correlation_id=None
        )

    @app.exception_handler(Exception)
    async def unexpected_problem(request: Request, error: Exception) -> JSONResponse:
        """Anything else that escaped: logged by class name only, answered as a generic 500."""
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

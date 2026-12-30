"""The FastAPI app: its routes and its error handlers.

    GET  /health
    POST /assistant/v1/chat            a question            routes/question.py
    POST /assistant/v1/chat/stream     the same, live        routes/streamed_question.py
    POST /assistant/v1/chat/approve    a human's decision    routes/decision.py

`create_app()` opens the long-lived objects at startup (`resources.py`). Every POST route goes
through `respond_and_log` (`request_log.py`): one HTTP answer and one log line per request.

- Tests call `create_app()` with fakes (scripted model, `httpx.MockTransport`, in-memory stores).
"""

import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from http import HTTPStatus

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..config.json_logs import correlation_id_var, get_logger
from ..config.settings import FleetAgentSettings
from ..tools.kafka.kafka_reader import TelemetrySource
from ..tools.mcp.server import McpServer
from ..tools.sql.maintenance_store import MaintenanceStore
from ..tools.sql.work_order_store import WorkOrderStore
from .contract.problems import problem_response
from .request_log import RequestLog, respond_and_log
from .resources import ModelFactory, open_resources
from .routes.decision import apply_decision
from .routes.question import answer_question
from .routes.shared_steps import OVERALL_TIMEOUT_S
from .routes.streamed_question import drain_streams, stream_question
from .security.bearer_token import correlation_id

CHAT_PATH = "/assistant/v1/chat"
CHAT_STREAM_PATH = "/assistant/v1/chat/stream"
APPROVE_PATH = "/assistant/v1/chat/approve"

_log = get_logger("api")


def create_app(
    settings: FleetAgentSettings,
    *,
    model_factory: ModelFactory | None = None,
    backend_transport: httpx.AsyncBaseTransport | None = None,
    maintenance: MaintenanceStore | None = None,
    telemetry: TelemetrySource | None = None,
    mcp_server: McpServer | None = None,
    work_orders: WorkOrderStore | None = None,
    overall_timeout_s: float = OVERALL_TIMEOUT_S,
    clock: Callable[[], float] = time.monotonic,
) -> FastAPI:
    """Build the app. Production passes only `settings`; tests inject the other arguments."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with open_resources(
            settings,
            model_factory=model_factory,
            backend_transport=backend_transport,
            maintenance=maintenance,
            telemetry=telemetry,
            mcp_server=mcp_server,
            work_orders=work_orders,
            overall_timeout_s=overall_timeout_s,
            clock=clock,
        ) as resources:
            app.state.resources = resources
            try:
                yield
            finally:
                # The running streams still use the resources: stop them before these close.
                await drain_streams(app.state.stream_tasks)

    app = FastAPI(
        title="RoboFleet AI fleet agent",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.stream_tasks = {}  # the running streams (`routes/streamed_question.py`)
    _add_error_handlers(app)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post(CHAT_PATH)
    async def chat(request: Request) -> Response:
        log = RequestLog("chat request", CHAT_PATH, correlation_id(request))
        return await respond_and_log(log, answer_question(request, log))

    @app.post(CHAT_STREAM_PATH)
    async def chat_stream(request: Request) -> Response:
        log = RequestLog("chat stream request", CHAT_STREAM_PATH, correlation_id(request))
        return await stream_question(request, log)

    @app.post(APPROVE_PATH)
    async def approve(request: Request) -> Response:
        log = RequestLog("approval request", APPROVE_PATH, correlation_id(request))
        return await respond_and_log(log, apply_decision(request, log))

    return app


def _add_error_handlers(app: FastAPI) -> None:
    """The errors raised outside a route's own code, as problem details too."""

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

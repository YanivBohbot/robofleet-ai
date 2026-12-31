"""The long-lived objects of the service: built once at startup, shared by every request.

`open_resources` builds them from the settings when the app starts and closes them when it stops.
`app.py` keeps the `Resources` in `app.state.resources`, where the routes read them.

- No AWS credentials: the model is None and a question answers 503; the rest still works.
- An optional source whose URL is not set is None, and its tool says so or is not offered.
- Tests replace the outside world here: scripted model, fake backend, in-memory stores.
"""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
from strands.models import Model
from strands.types.tools import AgentTool

from ..agent.fleet_request import FleetRequest
from ..agent.memory.conversation_memory import ConversationMemory
from ..agent.models.bedrock_model import aws_credentials_available, build_bedrock_model
from ..agent.tools.backend.backend_client import BackendClient, create_http_client
from ..agent.tools.data_sources import MaintenanceStore, TelemetrySource, WorkOrderStore
from ..agent.tools.incident_notes.mcp_server import McpServer
from ..agent.tools.incident_notes.mongodb_tools import describe_filter_fields, mongodb_server
from ..agent.tools.maintenance.maintenance_store import PostgresMaintenanceStore
from ..agent.tools.maintenance.work_order_store import PostgresWorkOrderStore, user_hash
from ..agent.tools.telemetry.kafka_reader import KafkaTelemetryReader
from ..agent.tools.tool_list import allowed_tool_names
from ..config.json_logs import get_logger
from ..config.settings import FleetAgentSettings
from .security.rate_limits import RateLimiter

ModelFactory = Callable[[], Model | None]  # tests return a scripted model, or None

_log = get_logger("api")


@dataclass
class Resources:
    backend: BackendClient
    model: Model | None  # None when no AWS credentials were found at startup
    maintenance: MaintenanceStore | None
    telemetry: TelemetrySource
    work_orders: WorkOrderStore | None  # None: no maintenance proposals (ADR-0020)
    memory: ConversationMemory
    mcp_tools: tuple[AgentTool, ...]  # listed when the MCP server started (ADR-0019)
    mcp_server: McpServer | None  # restarted when a tool call finds it dead
    token_limiter: RateLimiter  # before the backend check, key = token hash
    preauth_limiter: RateLimiter  # process-wide, one key, just before the backend is asked
    user_limiter: RateLimiter  # after it, key = the user's id
    llm_limiter: RateLimiter  # process-wide, one key, just before the model
    runs: asyncio.Semaphore  # agent runs at once; a request waits for a slot
    overall_timeout_s: float

    def new_fleet_request(
        self, token: str, correlation_id: str, user_id: str, role: str
    ) -> FleetRequest:
        """What the tools of one run may read: the token, the data sources, who is asking."""
        return FleetRequest(
            backend=self.backend,
            token=token,
            correlation_id=correlation_id,
            maintenance=self.maintenance,
            telemetry=self.telemetry,
            work_orders=self.work_orders,
            mcp_server=self.mcp_server,
            user_hash=user_hash(user_id),
            role=role,
        )


@asynccontextmanager
async def open_resources(
    settings: FleetAgentSettings,
    *,
    model_factory: ModelFactory | None,
    backend_transport: httpx.AsyncBaseTransport | None,
    maintenance: MaintenanceStore | None,
    telemetry: TelemetrySource | None,
    mcp_server: McpServer | None,
    work_orders: WorkOrderStore | None,
    overall_timeout_s: float,
    clock: Callable[[], float],
) -> AsyncIterator[Resources]:
    """Build everything, and close it at the end. An argument that is None comes from the
    settings; tests give their own."""
    http = create_http_client(settings.backend_url, backend_transport)
    model = model_factory() if model_factory is not None else _bedrock_model(settings)
    database_url = settings.database_url_value()
    if maintenance is None and database_url is not None:
        maintenance = PostgresMaintenanceStore(database_url)
    work_order_url = settings.work_order_database_url_value()
    if work_orders is None and work_order_url is not None:
        work_orders = PostgresWorkOrderStore(work_order_url)
    mongo_url = settings.mongo_mcp_url_value()
    if mcp_server is None and mongo_url is not None:
        mcp_server = mongodb_server(mongo_url)
    try:
        mcp_tools = () if mcp_server is None else await mcp_server.start()
        describe_filter_fields(mcp_tools)
        # At startup: no request is waiting for the event loop.
        memory_dir = str(Path(settings.memory_dir).resolve())  # noqa: ASYNC240
        resources = Resources(
            backend=BackendClient(http),
            model=model,
            maintenance=maintenance,
            telemetry=telemetry or KafkaTelemetryReader(settings.kafka_bootstrap_servers),
            work_orders=work_orders,
            memory=ConversationMemory(memory_dir),
            mcp_tools=mcp_tools,
            mcp_server=mcp_server,
            token_limiter=RateLimiter(settings.rate_limit_per_minute, clock=clock),
            preauth_limiter=RateLimiter(settings.preauth_per_minute, clock=clock),
            user_limiter=RateLimiter(settings.rate_limit_per_minute, clock=clock),
            llm_limiter=RateLimiter(settings.global_llm_per_minute, clock=clock),
            runs=asyncio.Semaphore(settings.max_concurrent_runs),  # inside the server's loop
            overall_timeout_s=overall_timeout_s,
        )
        _log_ready(settings, resources, memory_dir)
        yield resources
    finally:
        if mcp_server is not None:
            await mcp_server.stop()
        await http.aclose()


def _bedrock_model(settings: FleetAgentSettings) -> Model | None:
    """The shared Bedrock model, or None (chat answers 503) when no AWS credentials are found."""
    if not aws_credentials_available():
        _log.warning("no AWS credentials found: chat requests will answer 503")
        return None
    return build_bedrock_model(settings)


def _log_ready(settings: FleetAgentSettings, resources: Resources, memory_dir: str) -> None:
    # Every tool a run may get; the writing ones only under conditions (`agent/run_agent.py`).
    tools = allowed_tool_names(
        resources.mcp_tools, propose=resources.work_orders is not None, preferences=True
    )
    _log.info(
        "fleet agent ready",
        extra={
            "fields": {
                "backend_url": settings.backend_url,
                "model": settings.bedrock_model_id,
                "region": settings.aws_region,
                "llm_configured": resources.model is not None,
                "maintenance_history_configured": resources.maintenance is not None,
                "memory_dir": memory_dir,  # the eval checks it
                "maintenance_proposals_configured": resources.work_orders is not None,
                "tools": sorted(tools),
                "kafka_bootstrap_servers": settings.kafka_bootstrap_servers,
                "rate_limit_per_minute": settings.rate_limit_per_minute,
                "preauth_per_minute": settings.preauth_per_minute,
                "global_llm_per_minute": settings.global_llm_per_minute,
                "max_concurrent_runs": settings.max_concurrent_runs,
            }
        },
    )

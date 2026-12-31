"""The official MongoDB MCP server: its configuration, and the three tools the agent gets from it.

The tools only read, and their names start with `mongo_`. Why these three, and why they can only
read: docs/incident-notes.md. The life of the server is in `mcp_server.py`.

Strands concept: `MCPClient` turns the tools of another program into tools the agent uses like its
own. `tool_filters` chooses them, `prefix` renames them.

If the server does not start, the agent runs without these tools.
"""

import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mcp import StdioServerParameters
from strands.tools.mcp import MCPAgentTool, MCPClient

from ....config.json_logs import get_logger
from ....database_setup.mongodb.collections import INCIDENT_CATEGORIES, INCIDENT_SEVERITIES, SHIFTS
from .mcp_server import McpServer
from .stdio_transport import StdioTransport

_log = get_logger("mcp")

SERVER_ENTRY = (
    Path(__file__).resolve().parents[5]  # apps/ai-agent
    / "mcp-servers/mongodb/node_modules/mongodb-mcp-server/dist/esm/index.js"
)
# The server's own tool names (the filter matches them before the prefix is added).
ALLOWED_TOOLS = ["find", "count", "collection-schema"]
PREFIX = "mongo"  # the agent sees mongo_find, mongo_count, mongo_collection-schema
_DATE = {
    "type": "object",
    "properties": {"$date": {"type": "string", "description": "YYYY-MM-DD"}},
    "required": ["$date"],
}
_PERIOD = {
    "type": "object",
    "description": "From $gte (included) to $lt (excluded): for one day, $lt is the next day",
    "properties": {"$gte": _DATE, "$lt": _DATE},
}
# The fields the model may put in a condition (JSON schema), for `describe_filter_fields`.
FILTER_FIELDS: dict[str, Any] = {
    "robot_id": {"type": "string", "description": "Full robot id, for example rbt-sim-amr-0001"},
    "severity": {"type": "string", "enum": list(INCIDENT_SEVERITIES)},
    "category": {"type": "string", "enum": list(INCIDENT_CATEGORIES)},
    "shift": {"type": "string", "enum": list(SHIFTS)},
    "robots_mentioned": {
        "type": "string",
        "description": "shift_reports only: one full robot id, for example rbt-sim-amr-0001",
    },
    "occurred_at": _PERIOD,
    "shift_date": _PERIOD,
}
# Everything the server offers except the three tools above: `aggregate` (too long, ADR-0019),
# then categories and operation types (README "Disabled Tools"), then the remaining tool
# names. `tool_filters` below is a second, client-side allow-list over the same three names.
DISABLED_TOOLS = [
    "aggregate",
    "atlas",
    "atlas-local",
    "connect",
    "create",
    "update",
    "delete",
    "aggregate-db",
    "collection-indexes",
    "collection-storage-size",
    "db-stats",
    "disconnect",
    "explain",
    "export",
    "list-collections",
    "list-connections",
    "list-databases",
    "list-knowledge-sources",
    "mongodb-logs",
    "search-knowledge",
]


def server_environment(connection_string: str) -> dict[str, str]:
    """The child's whole configuration (README "Configuration Options", environment variables)."""
    return {
        "MDB_MCP_CONNECTION_STRING": connection_string,
        "MDB_MCP_TRANSPORT": "stdio",
        "MDB_MCP_READ_ONLY": "true",
        "MDB_MCP_DISABLED_TOOLS": ",".join(DISABLED_TOOLS),
        "MDB_MCP_DISABLE_SERVER_SIDE_JS": "true",  # no $where / $function / $accumulator
        "MDB_MCP_TIMEOUT_MS": "3000",  # a slow query fails instead of holding a request
        "MDB_MCP_QUERY_COUNT_TIMEOUT_MS": "2000",  # find's count phase (default 10 s)
        "MDB_MCP_MAX_DOCUMENTS_PER_QUERY": "20",  # find (server default 100)
        "MDB_MCP_MAX_BYTES_PER_QUERY": "65536",  # find (server default 16 MiB)
        "MDB_MCP_TELEMETRY": "disabled",  # on by default in the server
        "DO_NOT_TRACK": "1",
        "MDB_MCP_LOGGERS": "stderr",  # not "disk,mcp" (default): no log files, nothing to the model
    }


def describe_filter_fields(tools: Sequence[MCPAgentTool]) -> None:
    """Declare `FILTER_FIELDS` in the `filter` (find) and `query` (count) arguments, in place.

    The server declares both as an object without any named field, and Nova Lite then always sent
    `{}` (measured, ADR-0019). `MCPAgentTool.tool_spec` reads this schema each time
    (strands 1.70.0), and a restarted server keeps the same tools: once at startup is enough."""
    for tool in tools:
        arguments = tool.mcp_tool.input_schema.get("properties", {})
        for name in ("filter", "query"):
            if name in arguments:
                arguments[name] = {**arguments[name], "properties": FILTER_FIELDS}


def mongodb_server(connection_string: str) -> McpServer | None:
    """The server, not started yet, or None (logged) when Node.js or the npm package is missing."""
    node = shutil.which("node")
    if node is None or not SERVER_ENTRY.is_file():
        found = {"node_found": node is not None, "server_found": SERVER_ENTRY.is_file()}
        _log.warning("mongodb mcp server not available", extra={"fields": found})
        return None
    transport = StdioTransport(
        StdioServerParameters(
            command=node, args=[str(SERVER_ENTRY)], env=server_environment(connection_string)
        )
    )
    client = MCPClient(
        transport.connect, tool_filters={"allowed": list(ALLOWED_TOOLS)}, prefix=PREFIX
    )
    return McpServer(client, transport.abort)

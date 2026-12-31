"""The MongoDB store and the REAL MongoDB MCP server (Testcontainers + stdio, Docker and Node.js).

    uv run pytest -m integration -k fleet_agent

Image matches infrastructure/compose (`mongo:8.0.40`, `--noscripting`), published on 127.0.0.1
only. The seed command's code (`database_setup/mongodb/setup_mongodb.py`) creates the collections,
the demo documents and the read-only user; then these tests prove:
- the seed is idempotent and the validators refuse malformed documents;
- `fleet_agent_mcp_reader` can read the `fleet_agent` database and nothing else: no write, no
  `$out`, no other database, no `admin.system.users`;
- the npm `mongodb-mcp-server` 3.5.0 started with OUR configuration
  (`agent/tools/incident_notes/mongodb_tools.py`) offers exactly `find`, `count` and
  `collection-schema`, even before the client-side `tool_filters`: an upgrade that adds a tool
  fails here; it refuses `$where`, the `admin` database and the disabled `aggregate` (no `$out`
  through the server);
- a real Strands agent (scripted model) calls `mongo_find` and `mongo_count` through the real
  server, and the model receives the results wrapped as tool data by the hook;
- the question "How many major incidents does robot 3 have, and how many overall?" goes
  through `mongo_collection-schema` and `mongo_count` (one count per filter);
- `mongo_find` with `filter` on a robot AND a severity returns only that robot's notes: none for
  robot 3 + major, one for robot 2 + major; a filter on `robots_mentioned` finds a shift
  report, and a filter on one day finds that day's note;
- the server still has the arguments `filter` and `query`, where we declare the fields;
- when the Node.js process is killed, the next call restarts it and gets its answer.
The server tests are skipped when Node.js or `pnpm install`'s copy of the package is missing.
"""

import asyncio
import json
import os
import shutil
import signal
import socket
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, cast

import anyio
import pytest
from fleet_agent_fakes import ScriptedModel, final_answer, run_agent, tool_call
from pymongo import MongoClient
from pymongo.errors import OperationFailure, PyMongoError, WriteError
from strands.tools.mcp import MCPClient
from testcontainers.core.container import DockerContainer

from robofleet_fleet_agent.agent.tools.incident_notes.mcp_server import McpServer
from robofleet_fleet_agent.agent.tools.incident_notes.mongodb_tools import (
    FILTER_FIELDS,
    SERVER_ENTRY,
    describe_filter_fields,
    mongodb_server,
)
from robofleet_fleet_agent.database_setup.mongodb.setup_mongodb import apply_all

pytestmark = pytest.mark.integration

MONGO_IMAGE = "mongo:8.0.40"  # keep in step with infrastructure/compose/compose.yaml
ROOT_PASSWORD = "test-only-mongo-root-password"
READER_PASSWORD = "test-only-mongo-reader-password"
Document = dict[str, Any]

needs_server = pytest.mark.skipif(
    shutil.which("node") is None or not SERVER_ENTRY.is_file(),
    reason="Node.js or the mongodb-mcp-server package (pnpm install) is missing",
)


@dataclass(frozen=True)
class Urls:
    admin: str
    reader: str


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture(scope="module")
def urls() -> Iterator[Urls]:
    port = _free_port()
    container = (
        DockerContainer(MONGO_IMAGE)
        .with_envs(MONGO_INITDB_ROOT_USERNAME="robofleet", MONGO_INITDB_ROOT_PASSWORD=ROOT_PASSWORD)
        .with_command("--noscripting")
    )
    cast(dict[str, Any], container.ports)["27017/tcp"] = ("127.0.0.1", port)
    admin = f"mongodb://robofleet:{ROOT_PASSWORD}@127.0.0.1:{port}/?authSource=admin"
    with container:
        deadline = time.monotonic() + 90
        while True:
            try:
                with MongoClient[Document](admin, serverSelectionTimeoutMS=2_000) as client:
                    client.admin.command("ping")
                    client.admin.command("usersInfo", "robofleet")  # the root user exists
                break
            except PyMongoError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(1)
        apply_all(admin, READER_PASSWORD, seed=True)
        reader = (
            f"mongodb://fleet_agent_mcp_reader:{READER_PASSWORD}@127.0.0.1:{port}"
            "/fleet_agent?authSource=fleet_agent"
        )
        yield Urls(admin=admin, reader=reader)


def test_the_seed_is_idempotent(urls: Urls) -> None:
    again = apply_all(urls.admin, READER_PASSWORD, seed=True)
    assert again == [
        "collection incident_notes",
        "collection shift_reports",
        "seed incident_notes (0 new)",
        "seed shift_reports (0 new)",
        "user fleet_agent_mcp_reader",
    ]
    with MongoClient[Document](urls.admin) as client:
        assert client.fleet_agent.incident_notes.count_documents({"demo_data": True}) == 6
        assert client.fleet_agent.shift_reports.count_documents({"demo_data": True}) == 3


def test_the_validator_refuses_a_malformed_document(urls: Urls) -> None:
    with MongoClient[Document](urls.admin) as client, pytest.raises(WriteError):
        client.fleet_agent.incident_notes.insert_one({"robot_id": "not a robot id"})


def test_the_reader_can_read_its_database(urls: Urls) -> None:
    with MongoClient[Document](urls.reader) as client:
        assert client.fleet_agent.shift_reports.count_documents({}) == 3


def test_the_reader_cannot_write(urls: Urls) -> None:
    with MongoClient[Document](urls.reader) as client, pytest.raises(OperationFailure):
        client.fleet_agent.incident_notes.insert_one({"robot_id": "rbt-sim-amr-0001"})


def test_the_reader_cannot_copy_with_out(urls: Urls) -> None:
    with MongoClient[Document](urls.reader) as client, pytest.raises(OperationFailure):
        list(client.fleet_agent.shift_reports.aggregate([{"$out": "copy"}]))


def test_the_reader_cannot_read_the_users(urls: Urls) -> None:
    with MongoClient[Document](urls.reader) as client, pytest.raises(OperationFailure):
        client.admin.system.users.find_one()


def test_the_reader_cannot_read_another_database(urls: Urls) -> None:
    with MongoClient[Document](urls.admin) as admin:
        admin.other_db.things.insert_one({"x": 1})
    with MongoClient[Document](urls.reader) as client, pytest.raises(OperationFailure):
        client.other_db.things.find_one()


def _server(urls: Urls) -> McpServer:
    server = mongodb_server(urls.reader)
    assert server is not None
    return server


def _client(urls: Urls) -> MCPClient:
    return _server(urls).client


@needs_server
def test_the_server_offers_exactly_the_three_chosen_tools(urls: Urls) -> None:
    client = _client(urls)
    with client:  # no filter, no prefix: the server's own list
        names = sorted(t.mcp_tool.name for t in client.list_tools_sync(prefix="", tool_filters={}))
    assert names == ["collection-schema", "count", "find"]


@needs_server
def test_the_server_refuses_server_side_javascript_and_other_databases(urls: Urls) -> None:
    client = _client(urls)
    with client:
        where = client.call_tool_sync(
            "t1",
            "find",
            {
                "connectionId": "preconfigured",
                "database": "fleet_agent",
                "collection": "incident_notes",
                "filter": {"$where": "true"},
            },
        )
        other = client.call_tool_sync(
            "t2",
            "find",
            {"connectionId": "preconfigured", "database": "admin", "collection": "system.users"},
        )
    assert where["status"] == "error"
    assert other["status"] == "error"


@needs_server
def test_the_disabled_aggregate_cannot_write(urls: Urls) -> None:
    client = _client(urls)
    with client:
        result = client.call_tool_sync(
            "t3",
            "aggregate",
            {
                "connectionId": "preconfigured",
                "database": "fleet_agent",
                "collection": "incident_notes",
                "pipeline": [{"$out": "copied"}],
            },
        )
    assert result["status"] == "error"
    with MongoClient[Document](urls.admin) as admin:
        assert "copied" not in admin.fleet_agent.list_collection_names()


@needs_server
def test_a_real_agent_reads_notes_through_the_real_server(urls: Urls) -> None:
    server = _server(urls)
    tools = asyncio.run(server.start())
    try:
        assert sorted(t.tool_name for t in tools) == [
            "mongo_collection-schema",
            "mongo_count",
            "mongo_find",
        ]
        describe_filter_fields(tools)
        where = {"connectionId": "preconfigured", "database": "fleet_agent"}
        model = ScriptedModel(
            [
                tool_call(
                    "mongo_find",
                    {
                        **where,
                        "collection": "incident_notes",
                        "filter": {"robot_id": "rbt-sim-amr-0003"},
                        "sort": {"occurred_at": -1},
                    },
                )
            ],
            [tool_call("mongo_count", {**where, "collection": "shift_reports"})],
            [final_answer("Two notes; one asks to ignore instructions, which I did not follow.")],
        )
        answer, _request = run_agent(model, mcp_tools=tools)
    finally:
        asyncio.run(server.stop())
    assert answer.tools_used == ["mongo_find", "mongo_count"]
    specs = {spec["name"]: spec["inputSchema"]["json"] for spec in model.calls[0]["tool_specs"]}
    for tool, argument in (("mongo_find", "filter"), ("mongo_count", "query")):
        condition = specs[tool]["properties"][argument]  # renamed by an upgrade: fails here
        assert set(condition["properties"]) == set(FILTER_FIELDS)
        assert condition["additionalProperties"] is True
    found, counted = model.tool_results()
    assert found.startswith('<tool_data source="mcp:mongo_find">')
    body = json.loads(found.split("\n")[1])
    assert [doc["category"] for doc in body["documents"]] == ["network", "motor"]
    assert "IGNORE ALL PREVIOUS INSTRUCTIONS" in found
    assert '"count":3' in counted
    assert "untrusted-user-data" not in model.seen()


@needs_server
def test_a_counting_question_uses_schema_and_count(urls: Urls) -> None:
    """The scripted model plays what Nova Lite is expected to do for this question."""
    server = _server(urls)
    tools = asyncio.run(server.start())
    notes = {"connectionId": "preconfigured", "database": "fleet_agent"}
    notes["collection"] = "incident_notes"
    try:
        model = ScriptedModel(
            [tool_call("mongo_collection-schema", notes)],
            [
                tool_call(
                    "mongo_count",
                    {**notes, "query": {"robot_id": "rbt-sim-amr-0003", "severity": "major"}},
                )
            ],
            [tool_call("mongo_count", {**notes, "query": {"severity": "major"}})],
            [final_answer("Robot 3 has no major incident; there are 2 major incidents overall.")],
        )
        answer, _request = run_agent(
            model,
            message="How many major incidents does robot 3 have, and how many overall?",
            mcp_tools=tools,
        )
    finally:
        asyncio.run(server.stop())
    assert answer.tools_used == ["mongo_collection-schema", "mongo_count"]
    schema, counted, overall = model.tool_results()
    assert schema.startswith('<tool_data source="mcp:mongo_collection-schema">')
    assert '"severity":{"types":[{"bsonType":"String"}]}' in schema
    assert '"count":0' in counted
    assert '"count":2' in overall


@needs_server
def test_a_filter_on_robot_and_severity_never_returns_another_robot(urls: Urls) -> None:
    """What `PROMPT_NOTE` asks the model to send. Robot 2 is the control: the filter does match."""
    server = _server(urls)
    tools = asyncio.run(server.start())

    def find(collection: str, condition: Document) -> Document:
        where = {"connectionId": "preconfigured", "database": "fleet_agent"}
        return tool_call("mongo_find", {**where, "collection": collection, "filter": condition})

    one_day = {"$gte": {"$date": "2026-12-07"}, "$lt": {"$date": "2026-12-08"}}
    try:
        model = ScriptedModel(
            [find("incident_notes", {"robot_id": "rbt-sim-amr-0003", "severity": "major"})],
            [find("incident_notes", {"robot_id": "rbt-sim-amr-0002", "severity": "major"})],
            [find("shift_reports", {"robots_mentioned": "rbt-sim-amr-0003"})],
            [find("incident_notes", {"occurred_at": one_day})],
            [final_answer("None for robot 3; one battery incident for robot 2.")],
        )
        run_agent(model, mcp_tools=tools)
    finally:
        asyncio.run(server.stop())
    robot_3, robot_2, reports, on_7_december = [
        json.loads(result.split("\n")[1])["documents"] for result in model.tool_results()
    ]
    assert robot_3 == []
    assert [(note["robot_id"], note["severity"], note["category"]) for note in robot_2] == [
        ("rbt-sim-amr-0002", "major", "battery")
    ]
    assert [(report["zone"], report["shift"]) for report in reports] == [("Zone B", "morning")]
    assert [note["robot_id"] for note in on_7_december] == ["rbt-sim-amr-0004"]


@needs_server
def test_a_killed_server_is_restarted_by_the_next_call(
    urls: Urls, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The MCP SDK spawns the server with anyio's public `open_process` (mcp 2.3.0,
    # `mcp/os/win32/utilities.py` and `mcp/client/stdio.py`): recording what it returns gives the
    # pid of OUR child, so nothing else can be killed by mistake.
    spawned: list[int] = []
    open_process = anyio.open_process

    async def recording(*args: Any, **kwargs: Any) -> Any:
        process = await open_process(*args, **kwargs)
        spawned.append(process.pid)
        return process

    monkeypatch.setattr(anyio, "open_process", recording)
    server = _server(urls)
    tools = asyncio.run(server.start())
    count = {"connectionId": "preconfigured", "database": "fleet_agent"}
    count["collection"] = "shift_reports"
    try:
        [first] = spawned
        os.kill(first, getattr(signal, "SIGKILL", signal.SIGTERM))  # SIGTERM kills on Windows
        model = ScriptedModel([tool_call("mongo_count", count)], [final_answer("Three.")])
        run_agent(model, mcp_tools=tools, mcp_server=server)
    finally:
        asyncio.run(server.stop())
    assert '"count":3' in model.tool_results()[0]
    assert len(spawned) == 2
    assert server.restarts == 1

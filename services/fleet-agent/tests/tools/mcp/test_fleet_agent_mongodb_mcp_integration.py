"""The MongoDB store and the REAL MongoDB MCP server (Testcontainers + stdio, Docker and Node.js).

    uv run pytest -m integration -k fleet_agent

Image matches infrastructure/compose (`mongo:8.0.40`, `--noscripting`), published on 127.0.0.1
only. The seed command's code (`mongo/apply.py`) creates the collections, the demo documents and
the read-only user; then these tests prove:
- the seed is idempotent and the validators refuse malformed documents;
- `fleet_agent_mcp_reader` can read the `fleet_agent` database and nothing else: no write, no
  `$out`, no other database, no `admin.system.users`;
- the npm `mongodb-mcp-server` 3.5.0 started with OUR configuration (`tools/mcp/mongodb.py`)
  offers exactly `find`, `count`, `aggregate` and `collection-schema`, even before the
  client-side `tool_filters`: an upgrade that adds a tool fails here; it refuses `$where`, the
  `admin` database and an `aggregate` that would write (`$out`);
- a real Strands agent (scripted model) calls `mongo_find` and `mongo_count` through the real
  server, and the model receives the results wrapped as tool data by the hook;
- the question "How many major incidents does robot 3 have, and how do incidents split by
  severity?" goes through `mongo_collection-schema`, `mongo_count` and `mongo_aggregate`.
The server tests are skipped when Node.js or `pnpm install`'s copy of the package is missing.
"""

import asyncio
import json
import shutil
import socket
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, cast

import pytest
from fleet_agent_fakes import ScriptedModel, final_answer, run_agent, tool_call
from pymongo import MongoClient
from pymongo.errors import OperationFailure, PyMongoError, WriteError
from strands.tools.mcp import MCPClient
from testcontainers.core.container import DockerContainer

from robofleet_fleet_agent.mongo.apply import apply_all
from robofleet_fleet_agent.tools.mcp.mongodb import (
    SERVER_ENTRY,
    mongodb_client,
    start_mcp_tools,
    stop_mcp_client,
)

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


def _client(urls: Urls) -> MCPClient:
    client = mongodb_client(urls.reader)
    assert client is not None
    return client


@needs_server
def test_the_server_offers_exactly_the_four_chosen_tools(urls: Urls) -> None:
    client = _client(urls)
    with client:  # no filter, no prefix: the server's own list
        names = sorted(t.mcp_tool.name for t in client.list_tools_sync(prefix="", tool_filters={}))
    assert names == ["aggregate", "collection-schema", "count", "find"]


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
def test_an_aggregate_that_would_write_is_refused(urls: Urls) -> None:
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
    client = _client(urls)
    tools = asyncio.run(start_mcp_tools(client))
    try:
        assert sorted(t.tool_name for t in tools) == [
            "mongo_aggregate",
            "mongo_collection-schema",
            "mongo_count",
            "mongo_find",
        ]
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
        asyncio.run(stop_mcp_client(client))
    assert answer.tools_used == ["mongo_find", "mongo_count"]
    found, counted = model.tool_results()
    assert found.startswith('<tool_data source="mcp:mongo_find">')
    body = json.loads(found.split("\n")[1])
    assert [doc["category"] for doc in body["documents"]] == ["network", "motor"]
    assert "IGNORE ALL PREVIOUS INSTRUCTIONS" in found
    assert '"count":3' in counted
    assert "untrusted-user-data" not in model.seen()


@needs_server
def test_a_counting_question_uses_schema_count_and_aggregate(urls: Urls) -> None:
    """The scripted model plays what Nova Lite is expected to do for this question."""
    client = _client(urls)
    tools = asyncio.run(start_mcp_tools(client))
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
            [
                tool_call(
                    "mongo_aggregate",
                    {
                        **notes,
                        "pipeline": [
                            {"$group": {"_id": "$severity", "n": {"$sum": 1}}},
                            {"$sort": {"_id": 1}},
                        ],
                    },
                )
            ],
            [final_answer("Robot 3 has no major incident; 2 major, 1 info and 3 minor overall.")],
        )
        answer, _request = run_agent(
            model,
            message="How many major incidents does robot 3 have, and how do incidents split "
            "by severity?",
            mcp_tools=tools,
        )
    finally:
        asyncio.run(stop_mcp_client(client))
    assert answer.tools_used == ["mongo_collection-schema", "mongo_count", "mongo_aggregate"]
    schema, counted, grouped = model.tool_results()
    assert schema.startswith('<tool_data source="mcp:mongo_collection-schema">')
    assert '"severity":{"types":[{"bsonType":"String"}]}' in schema
    assert '"count":0' in counted
    groups = json.loads(grouped.split("\n")[1])["documents"]
    assert groups == [{"_id": "info", "n": 1}, {"_id": "major", "n": 2}, {"_id": "minor", "n": 3}]

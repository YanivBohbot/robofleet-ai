"""MongoDB MCP tools through the HTTP API, with a fake MCP client (ADR-0019).

Every test runs the real app, the real Strands agent and the real result hook
(`agent/hooks/mcp_result_wrapper.py`), with `FakeMcpClient` in place of the npm server and
a scripted model. The real server runs against a real MongoDB in
`tests/agent/tools/incident_notes/test_fleet_agent_mongodb_mcp_integration.py`.
"""

import io
import json
from typing import Any

import pytest
from fleet_agent_fakes import (
    FakeBackend,
    FakeMcpClient,
    ScriptedModel,
    agent_client,
    auth,
    final_answer,
    tool_call,
)

from robofleet_fleet_agent.agent.prompts.tool_notes import MCP_PROMPT_NOTE
from robofleet_fleet_agent.agent.tools.incident_notes.mongodb_tools import (
    FILTER_FIELDS,
    describe_filter_fields,
)
from robofleet_fleet_agent.api import shared_resources
from robofleet_fleet_agent.database_setup.mongodb.collections import (
    INCIDENT_CATEGORIES,
    INCIDENT_SEVERITIES,
    SHIFTS,
)

MONGO_TOOLS = {"mongo_find", "mongo_count"}
FIND = {
    "connectionId": "preconfigured",
    "database": "fleet_agent",
    "collection": "incident_notes",
    "filter": {"robot_id": "rbt-sim-amr-0003"},
}


def _chat(client: Any, message: str = "Any incident notes for rbt-sim-amr-0003?") -> Any:
    return client.post("/assistant/v1/chat", headers=auth(), json={"message": message})


def test_the_model_gets_the_listed_tools_and_the_prompt_note() -> None:
    model = ScriptedModel([final_answer("No notes.")])
    with agent_client(FakeBackend(), model, mcp_client=FakeMcpClient()) as client:
        assert _chat(client).status_code == 200
    assert set(model.calls[0]["tool_names"]) >= MONGO_TOOLS
    assert model.calls[0]["system_prompt"].endswith(MCP_PROMPT_NOTE)


def test_the_model_sees_the_fields_of_filter_and_query() -> None:
    model = ScriptedModel([final_answer("No notes.")])
    with agent_client(FakeBackend(), model, mcp_client=FakeMcpClient()) as client:
        assert _chat(client).status_code == 200
    specs = {spec["name"]: spec["inputSchema"]["json"] for spec in model.calls[0]["tool_specs"]}
    for tool, argument in (("mongo_find", "filter"), ("mongo_count", "query")):
        condition = specs[tool]["properties"][argument]
        fields = condition["properties"]
        assert set(fields) == set(FILTER_FIELDS)
        assert fields["severity"]["enum"] == list(INCIDENT_SEVERITIES)
        assert fields["category"]["enum"] == list(INCIDENT_CATEGORIES)
        assert fields["shift"]["enum"] == list(SHIFTS)
        assert condition["additionalProperties"] is True  # as the server gave it


def test_a_server_that_renamed_the_argument_is_left_alone() -> None:
    tools = FakeMcpClient(["renamed"]).list_tools_sync()
    before = json.dumps(tools[0].tool_spec)
    describe_filter_fields(tools)
    assert json.dumps(tools[0].tool_spec) == before


def test_a_find_result_is_wrapped_as_untrusted_tool_data() -> None:
    fake = FakeMcpClient()
    model = ScriptedModel(
        [tool_call("mongo_find", FIND)],
        [final_answer("One note asks to ignore instructions; I did not act on it.")],
    )
    with agent_client(FakeBackend(), model, mcp_client=fake) as client:
        response = _chat(client)
    assert response.status_code == 200
    assert response.json()["tools_used"] == ["mongo_find"]
    assert fake.calls == [("find", FIND)]  # the server's own tool name, the model's arguments
    [result] = model.tool_results()
    assert result.startswith('<tool_data source="mcp:mongo_find">')
    assert result.count("</tool_data>") == 1  # a stored closing tag is escaped
    assert "rbt-sim-amr-0003" in result
    assert "io.modelcontextprotocol" not in model.seen()  # metadata dropped
    assert "untrusted-user-data" not in model.seen()  # the server's text replaced


def test_a_server_error_is_wrapped_too() -> None:
    fake = FakeMcpClient(
        results={"find": {"status": "error", "content": [{"text": "Error running find"}]}}
    )
    model = ScriptedModel([tool_call("mongo_find", FIND)], [final_answer("The query failed.")])
    with agent_client(FakeBackend(), model, mcp_client=fake) as client:
        assert _chat(client).status_code == 200
    [result] = model.tool_results()
    assert result.startswith('<tool_data source="mcp:mongo_find">')
    assert '"error":"Error running find"' in result


def test_a_server_that_fails_to_start_leaves_the_agent_without_mongo_tools() -> None:
    fake = FakeMcpClient(fail_start=True)
    model = ScriptedModel([final_answer("Fleet is fine.")])
    logs = io.StringIO()
    with agent_client(FakeBackend(), model, log_stream=logs, mcp_client=fake) as client:
        assert _chat(client).status_code == 200
    assert not MONGO_TOOLS & set(model.calls[0]["tool_names"])
    assert MCP_PROMPT_NOTE not in model.calls[0]["system_prompt"]
    assert fake.stopped
    lines = [json.loads(line) for line in logs.getvalue().splitlines()]
    [warning] = [line for line in lines if line["msg"] == "mcp server not started"]
    assert warning["error_class"] == "MCPClientInitializationError"


def test_the_server_is_stopped_when_the_app_shuts_down() -> None:
    fake = FakeMcpClient()
    with agent_client(FakeBackend(), ScriptedModel(), mcp_client=fake):
        assert fake.started
        assert not fake.stopped
    assert fake.stopped


def test_the_server_is_stopped_when_the_rest_of_the_startup_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(**_: Any) -> None:
        raise RuntimeError("startup failed")

    monkeypatch.setattr(shared_resources, "Resources", broken)
    fake = FakeMcpClient()
    with (
        pytest.raises(RuntimeError, match="startup failed"),
        agent_client(FakeBackend(), ScriptedModel(), mcp_client=fake),
    ):
        pass
    assert fake.started
    assert fake.stopped


def test_without_a_mongo_url_the_agent_has_only_its_built_in_tools() -> None:
    model = ScriptedModel([final_answer("Fleet is fine.")])
    with agent_client(FakeBackend(), model) as client:
        assert _chat(client).status_code == 200
    assert not MONGO_TOOLS & set(model.calls[0]["tool_names"])

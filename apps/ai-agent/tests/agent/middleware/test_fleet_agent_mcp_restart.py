"""A dead MCP server seen from a request: restarted once, or a fixed error, never the raw text.

Every test runs the real app and the real agent (scripted model, `FakeMcpClient`). The restart
itself is tested in `tests/agent/tools/incident_notes/test_fleet_agent_mcp_server.py`.
"""

import io
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, cast

import httpx
import pytest
from fleet_agent_fakes import (
    DEAD_TEXT,
    GOOD_TOKEN,
    OTHER_TOKEN,
    FakeBackend,
    FakeMcpClient,
    ScriptedModel,
    agent_client,
    auth,
    final_answer,
    tool_call,
)

from robofleet_fleet_agent.agent.middleware.mcp_restart import SOURCE_DOWN
from robofleet_fleet_agent.agent.tools.incident_notes import mcp_server as server_module

COUNT = tool_call("mongo_count", {"collection": "secret-collection"})
NOT_RUNNING = "session is not running"


def ask(client: Any, token: str = GOOD_TOKEN) -> httpx.Response:
    response = client.post(
        "/assistant/v1/chat", headers=auth(token), json={"message": "How many incident notes?"}
    )
    return cast(httpx.Response, response)


def log_lines(stream: io.StringIO, message: str) -> list[dict[str, Any]]:
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    return [line for line in lines if line["msg"] == message]


def audit_lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [line for line in log_lines(stream, "tool call") if line["tool"] == "mongo_count"]


def assert_source_down(result: str) -> None:
    assert result.startswith('<tool_data source="mcp:mongo_count">')
    assert result.count("tool_data") == 2  # wrapped once, by the hook
    assert SOURCE_DOWN in result


def test_a_dead_server_is_restarted_and_the_call_succeeds() -> None:
    fake = FakeMcpClient()
    model = ScriptedModel([COUNT], [final_answer("Six notes.")])
    stream = io.StringIO()
    with agent_client(FakeBackend(), model, log_stream=stream, mcp_client=fake) as client:
        fake.die()
        response = ask(client)

    assert response.status_code == 200
    assert response.json()["tools_used"] == ["mongo_count"]
    [result] = model.tool_results()
    assert '"count":6' in result
    assert DEAD_TEXT not in model.seen()
    assert fake.starts == 2
    assert len(fake.calls) == 2
    # The hooks ran once: one audit line, with the final outcome.
    [audit] = audit_lines(stream)
    assert (audit["outcome"], audit["error_class"]) == ("ok", None)
    [restart] = log_lines(stream, "mcp server restart")
    assert restart["outcome"] == "ok"
    assert restart["correlation_id"] == response.json()["correlation_id"]
    # Strands' thread lives on for other requests: it must not keep this one's id.
    assert fake.start_correlation_ids == [None, None]
    assert "secret-collection" not in stream.getvalue()


def test_parallel_calls_of_one_turn_share_one_restart() -> None:
    fake = FakeMcpClient()
    model = ScriptedModel([COUNT, tool_call("mongo_find", {}), COUNT], [final_answer("Six.")])
    with agent_client(FakeBackend(), model, mcp_client=fake) as client:
        fake.die()
        assert ask(client).status_code == 200
    assert fake.starts == 2
    assert len(model.tool_results()) == 3
    assert "error" not in " ".join(model.tool_results())


def test_two_users_share_one_restart() -> None:
    fake = FakeMcpClient()
    # The two runs share the model: both first turns ask for the tool, whatever their order.
    model = ScriptedModel([COUNT], [COUNT], [final_answer("Six.")], [final_answer("Six.")])
    with agent_client(FakeBackend(), model, mcp_client=fake) as client:
        fake.die()
        fake.starting.clear()
        fake.may_start.clear()
        both_called = threading.Event()
        fake.on_call = lambda: both_called.set() if len(fake.calls) == 2 else None
        with ThreadPoolExecutor(2) as pool:
            answers = [pool.submit(ask, client, token) for token in (GOOD_TOKEN, OTHER_TOKEN)]
            assert both_called.wait(10)  # both on the dead server: the restart is held back
            assert fake.starting.wait(10)
            fake.may_start.set()
            assert [answer.result(20).status_code for answer in answers] == [200, 200]
    assert fake.starts == 2
    assert SOURCE_DOWN not in model.seen()


def test_a_failed_restart_is_a_fixed_error_and_the_other_tools_still_work() -> None:
    fake = FakeMcpClient()
    model = ScriptedModel(
        [COUNT],  # dead: the restart fails
        [COUNT, tool_call("get_fleet_live_state")],  # the stopped client now raises
        [final_answer("The notes are unavailable; the fleet is fine.")],
    )
    stream = io.StringIO()
    with agent_client(FakeBackend(), model, log_stream=stream, mcp_client=fake) as client:
        fake.die()
        fake.fail_start = True
        response = ask(client)

    assert response.status_code == 200
    first, second, live = model.tool_results()
    assert_source_down(first)
    assert_source_down(second)
    assert "rbt-sim-amr-0001" in live
    assert DEAD_TEXT not in model.seen()
    assert NOT_RUNNING not in model.seen()
    assert fake.starts == 2  # the second call came during the delay
    classes = [audit["error_class"] for audit in audit_lines(stream)]
    assert classes == [None, "MCPClientInitializationError"]


def test_a_server_that_dies_again_during_the_second_call_is_a_fixed_error() -> None:
    fake = FakeMcpClient()
    model = ScriptedModel([COUNT], [final_answer("Unavailable.")])
    with agent_client(FakeBackend(), model, mcp_client=fake) as client:
        fake.dies_at_once = True
        fake.die()
        assert ask(client).status_code == 200
    [result] = model.tool_results()
    assert_source_down(result)
    assert DEAD_TEXT not in model.seen()
    assert (fake.starts, len(fake.calls)) == (2, 2)


@pytest.mark.parametrize("reported_by_the_server", [True, False])
def test_a_bad_query_on_a_live_server_reaches_the_model_unchanged(
    reported_by_the_server: bool,
) -> None:
    error: dict[str, Any] = {"status": "error", "content": [{"text": "unknown operator: $foo"}]}
    if reported_by_the_server:
        error["isError"] = True  # it answered: not even a health check
    fake = FakeMcpClient(results={"count": error})
    model = ScriptedModel([COUNT], [final_answer("The query failed.")])
    with agent_client(FakeBackend(), model, mcp_client=fake) as client:
        assert ask(client).status_code == 200
    assert '"error":"unknown operator: $foo"' in model.tool_results()[0]
    assert len(fake.calls) == 1
    assert fake.starts == 1
    assert fake.health_checks == (1 if reported_by_the_server else 2)


def test_a_call_our_own_cancel_signal_ended_is_not_a_dead_server() -> None:
    cancelled = {"status": "error", "content": [{"text": "cancelled locally"}], "cancelled": True}
    fake = FakeMcpClient(results={"count": cancelled})
    model = ScriptedModel([COUNT], [final_answer("Cancelled.")])
    with agent_client(FakeBackend(), model, mcp_client=fake) as client:
        assert ask(client).status_code == 200
    assert "cancelled locally" in model.tool_results()[0]
    assert (fake.health_checks, fake.starts, len(fake.calls)) == (1, 1, 1)


def test_a_bad_query_during_the_restart_delay_is_still_the_servers_own_error() -> None:
    fake = FakeMcpClient()
    bad_query = {"status": "error", "content": [{"text": "unknown operator: $foo"}]}
    model = ScriptedModel([COUNT], [tool_call("mongo_find", {})], [final_answer("Failed.")])
    fake.results = {"find": bad_query}
    with agent_client(FakeBackend(), model, mcp_client=fake) as client:
        fake.die()
        assert ask(client).status_code == 200
    assert "unknown operator: $foo" in model.tool_results()[1]
    assert fake.starts == 2


def test_the_request_deadline_does_not_wait_for_a_slow_restart() -> None:
    fake = FakeMcpClient()
    model = ScriptedModel([COUNT], [COUNT], [final_answer("Six.")])
    with agent_client(FakeBackend(), model, mcp_client=fake, overall_timeout_s=6.0) as client:
        fake.die()
        fake.may_start.clear()
        assert ask(client).status_code == 504  # the agent's own deadline, after 4 s
        fake.may_start.set()  # the restart was not cancelled with the request
        assert ask(client).status_code == 200
    assert fake.starts == 2
    assert len(model.calls) == 3


def test_shutdown_ends_a_restart_that_a_request_stopped_waiting_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server_module, "RECOVERY_WAIT_S", 0.1)
    fake = FakeMcpClient()
    model = ScriptedModel([COUNT], [final_answer("Unavailable.")])
    with agent_client(FakeBackend(), model, mcp_client=fake) as client:
        fake.die()
        fake.may_start.clear()
        assert ask(client).status_code == 200
        assert_source_down(model.tool_results()[0])
        assert fake.starts == 2
    assert fake.aborted
    assert fake.stopped

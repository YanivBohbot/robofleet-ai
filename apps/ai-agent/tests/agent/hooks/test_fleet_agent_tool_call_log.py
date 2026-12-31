"""The log line of each tool call, and the list of the tools that succeeded."""

import io
import json

from fleet_agent_fakes import (
    GOOD_TOKEN,
    FakeBackend,
    ScriptedModel,
    final_answer,
    run_agent,
    tool_call,
)

from robofleet_fleet_agent.agent.tools.mark_as_data import render_tool_data
from robofleet_fleet_agent.config.json_logs import configure_logging


def test_the_audit_log_has_one_line_per_tool_call_without_payloads() -> None:
    stream = io.StringIO()
    configure_logging(stream=stream)
    model = ScriptedModel(
        [
            tool_call("get_robot_live_state", {"robot_id": "rbt-sim-amr-0003"}),
            tool_call("drive_forward", {"secret": "x"}),
        ],
        [final_answer("ok")],
    )
    run_agent(model, FakeBackend())
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    tool_lines = [line for line in lines if line.get("msg") == "tool call"]
    by_tool = {line["tool"]: line for line in tool_lines}
    assert by_tool["get_robot_live_state"]["outcome"] == "ok"
    assert isinstance(by_tool["get_robot_live_state"]["duration_ms"], float)
    assert by_tool["not_allowed"]["outcome"] == "cancelled"  # the invented name is not logged
    assert by_tool["FleetAnswer"]["outcome"] == "ok"
    assert all(line["correlation_id"] for line in tool_lines)
    text = stream.getvalue()
    for leaked in (GOOD_TOKEN, "rbt-sim-amr-0003", "drive_forward", "battery_percentage"):
        assert leaked not in text


def test_a_failed_tool_is_never_listed_as_used() -> None:
    # The dashboard shows `tools_used` as "Data used: ...": a call that failed gave no data.
    unknown = tool_call("get_robot_live_state", {"robot_id": "rbt-sim-amr-0099"})
    model = ScriptedModel([unknown], [final_answer("not found")])
    answer, _ = run_agent(model, FakeBackend())
    assert answer.tools_used == []


def test_a_tool_that_failed_then_succeeded_is_listed_once() -> None:
    unknown = tool_call("get_robot_live_state", {"robot_id": "rbt-sim-amr-0099"})
    known = tool_call("get_robot_live_state", {"robot_id": "rbt-sim-amr-0003"})
    model = ScriptedModel([unknown], [known], [final_answer("Robot 3 is moving.")])
    answer, _ = run_agent(model, FakeBackend())
    assert answer.tools_used == ["get_robot_live_state"]


def test_a_data_error_is_sent_as_an_error_result_and_audited_as_error() -> None:
    stream = io.StringIO()
    configure_logging(stream=stream)
    model = ScriptedModel(
        [tool_call("get_robot_live_state", {"robot_id": "rbt-sim-amr-0099"})],
        [final_answer("not found")],
    )
    run_agent(model, FakeBackend())
    # The model gets exactly the same wrapped text as before, now with status "error".
    expected = render_tool_data(
        "GET /api/v1/robots/rbt-sim-amr-0099/live",
        {"error": "robot not found: no registered robot rbt-sim-amr-0099"},
    )
    assert model.tool_results() == [expected]
    blocks = [
        block["toolResult"]
        for message in model.calls[-1]["messages"]
        for block in message.get("content", [])
        if "toolResult" in block
    ]
    assert [block["status"] for block in blocks] == ["error"]
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    [audit] = [line for line in lines if line.get("tool") == "get_robot_live_state"]
    assert audit["outcome"] == "error"
    assert audit["error_class"] is None  # a data error, not an exception

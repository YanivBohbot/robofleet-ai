"""The two hooks: the allow-list guard (with the tool budget) and the audit log."""

import io
import json
from typing import Any

import pytest
from fleet_agent_fakes import (
    GOOD_TOKEN,
    FakeBackend,
    FakeWorkOrderStore,
    ScriptedModel,
    agent_client,
    auth,
    final_answer,
    run_agent,
    tool_call,
)

from robofleet_fleet_agent.api.app import CHAT_PATH
from robofleet_fleet_agent.config.json_logs import configure_logging
from robofleet_fleet_agent.context.tool_data import render_tool_data
from robofleet_fleet_agent.hooks.tool_guard import BUDGET_SPENT, NOT_ALLOWED
from robofleet_fleet_agent.middleware.backend_errors import INVALID_ARGUMENTS


def test_a_tool_that_is_not_allowed_is_cancelled_and_never_listed() -> None:
    backend = FakeBackend()
    model = ScriptedModel(
        [tool_call("move_robot", {"robot_id": "rbt-sim-amr-0003", "x": 0})],
        [final_answer("I cannot.", refused=True)],
    )
    answer, request = run_agent(model, backend)
    assert NOT_ALLOWED in model.tool_results()[0]
    assert answer.tools_used == []
    assert request.tool_calls_spent == 0
    assert backend.paths() == []


def test_the_tool_budget_cancels_the_seventh_call() -> None:
    calls = [tool_call("get_robot_live_state", {"robot_id": "rbt-sim-amr-0001"})] * 7
    model = ScriptedModel(calls, [final_answer("done")])
    answer, request = run_agent(model, FakeBackend())
    results = model.tool_results()
    assert len(results) == 7
    assert sum(BUDGET_SPENT in result for result in results) == 1
    assert request.tool_calls_spent == 6
    assert answer.tools_used == ["get_robot_live_state"]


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


@pytest.mark.parametrize(
    "refused",
    [
        tool_call("get_robot_live_state", {"robot_id": "rbt-\ud800"}),
        tool_call(
            "propose_maintenance",
            {"robot_id": "rbt-sim-amr-0005", "summary": "Hot \ud800", "priority": "low"},
        ),
        final_answer("Robot 4 \ud800"),
    ],
)
def test_a_call_with_text_that_cannot_be_saved_is_refused_and_forgotten(refused: Any) -> None:
    # Kept in the history, it would make every save of the user's memory fail: a 500.
    model = ScriptedModel([refused], [final_answer("First.")], [final_answer("Second.")])
    log = io.StringIO()
    options: dict[str, Any] = {"work_orders": FakeWorkOrderStore(), "log_stream": log}
    with agent_client(FakeBackend(role="ADMIN"), model, **options) as client:
        answers = [
            client.post(CHAT_PATH, json={"message": question}, headers=auth())
            for question in ("First?", "Second?")
        ]
    assert [answer.status_code for answer in answers] == [200, 200]
    assert [answer.json()["answer"] for answer in answers] == ["First.", "Second."]
    assert answers[0].json()["tools_used"] == []
    remembered = json.dumps(model.calls[-1]["messages"])
    assert "First?" in remembered
    assert INVALID_ARGUMENTS in remembered
    assert "ud800" not in remembered
    assert '"outcome": "cancelled"' in log.getvalue()

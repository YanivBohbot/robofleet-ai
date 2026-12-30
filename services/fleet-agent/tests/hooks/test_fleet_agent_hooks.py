"""The two hooks: the allow-list guard (with the tool budget) and the audit log."""

import asyncio
import io
import json
from typing import Any

from fleet_agent_fakes import (
    GOOD_TOKEN,
    FakeBackend,
    FakeMaintenanceStore,
    FakeTelemetrySource,
    ScriptedModel,
    final_answer,
    tool_call,
)

from robofleet_fleet_agent.agents.run_agent import run_fleet_agent
from robofleet_fleet_agent.config.json_logs import configure_logging
from robofleet_fleet_agent.context.request_context import FleetRequest
from robofleet_fleet_agent.context.tool_data import render_tool_data
from robofleet_fleet_agent.hooks.tool_guard import BUDGET_SPENT, NOT_ALLOWED
from robofleet_fleet_agent.tools.backend.backend_client import BackendClient, create_http_client


def _run(model: ScriptedModel, backend: FakeBackend) -> tuple[Any, FleetRequest]:
    async def scenario() -> tuple[Any, FleetRequest]:
        async with create_http_client("http://127.0.0.1:3000", backend.transport) as http:
            request = FleetRequest(
                backend=BackendClient(http),
                token=GOOD_TOKEN,
                correlation_id="00000000-0000-4000-8000-000000000002",
                maintenance=FakeMaintenanceStore(),
                telemetry=FakeTelemetrySource(),
            )
            answer = await run_fleet_agent(
                model, message="question", history=[], request=request, deadline_s=10.0
            )
            return answer, request

    return asyncio.run(scenario())


def test_a_tool_that_is_not_allowed_is_cancelled_and_never_listed() -> None:
    backend = FakeBackend()
    model = ScriptedModel(
        [tool_call("move_robot", {"robot_id": "rbt-sim-amr-0003", "x": 0})],
        [final_answer("I cannot.", refused=True)],
    )
    answer, request = _run(model, backend)
    assert NOT_ALLOWED in model.tool_results()[0]
    assert answer.tools_used == []
    assert request.tool_calls_spent == 0
    assert backend.paths() == []


def test_the_tool_budget_cancels_the_seventh_call() -> None:
    calls = [tool_call("get_robot_live_state", {"robot_id": "rbt-sim-amr-0001"})] * 7
    model = ScriptedModel(calls, [final_answer("done")])
    answer, request = _run(model, FakeBackend())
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
    _run(model, FakeBackend())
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
    answer, _ = _run(model, FakeBackend())
    assert answer.tools_used == []


def test_a_tool_that_failed_then_succeeded_is_listed_once() -> None:
    unknown = tool_call("get_robot_live_state", {"robot_id": "rbt-sim-amr-0099"})
    known = tool_call("get_robot_live_state", {"robot_id": "rbt-sim-amr-0003"})
    model = ScriptedModel([unknown], [known], [final_answer("Robot 3 is moving.")])
    answer, _ = _run(model, FakeBackend())
    assert answer.tools_used == ["get_robot_live_state"]


def test_a_data_error_is_sent_as_an_error_result_and_audited_as_error() -> None:
    stream = io.StringIO()
    configure_logging(stream=stream)
    model = ScriptedModel(
        [tool_call("get_robot_live_state", {"robot_id": "rbt-sim-amr-0099"})],
        [final_answer("not found")],
    )
    _run(model, FakeBackend())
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

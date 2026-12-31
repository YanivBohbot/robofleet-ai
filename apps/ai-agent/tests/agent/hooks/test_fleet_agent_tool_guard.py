"""The tool guard: the allow-list, the tool budget and the arguments that cannot be saved."""

import io
import json
from typing import Any, cast

import pytest
from fleet_agent_fakes import (
    FakeBackend,
    FakeWorkOrderStore,
    ScriptedModel,
    agent_client,
    auth,
    final_answer,
    run_agent,
    tool_call,
)
from strands import Agent
from strands.hooks import BeforeToolCallEvent

from robofleet_fleet_agent.agent.hooks.tool_guard import BUDGET_SPENT, NOT_ALLOWED, ToolGuard
from robofleet_fleet_agent.agent.middleware.failed_tool_calls import INVALID_ARGUMENTS
from robofleet_fleet_agent.api.app import CHAT_PATH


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


def nested(levels: int) -> dict[str, Any]:
    arguments: dict[str, Any] = {}
    for _ in range(levels - 1):
        arguments = {"a": arguments}
    return arguments


@pytest.mark.parametrize(("levels", "refused"), [(20, False), (21, True), (100_000, True)])
def test_arguments_nested_too_deep_are_refused_and_emptied(levels: int, refused: bool) -> None:
    tool_use = {"toolUseId": "t", "name": "FleetAnswer", "input": nested(levels)}
    event = BeforeToolCallEvent(
        agent=cast(Agent, None),
        selected_tool=None,
        tool_use=cast(Any, tool_use),
        invocation_state={},
    )
    ToolGuard(frozenset(), "FleetAnswer").check_tool_call(event)
    assert event.cancel_tool == (INVALID_ARGUMENTS if refused else False)
    assert (tool_use["input"] == {}) is refused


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

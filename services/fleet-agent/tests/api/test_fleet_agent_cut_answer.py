"""An answer cut at the output-token limit (800 per model call) is a limit, not an outage.

Strands raises `MaxTokensReachedException` for it, where the other limits give a stop reason. The
user must get the same fixed "incomplete" answer on every route, keep a usable memory, and still
be told what was decided when the cut comes after a maintenance decision.
"""

import io
import json
from pathlib import Path
from typing import Any

import pytest
from fleet_agent_fakes import (
    CUT_AT_TOKEN_LIMIT,
    FakeBackend,
    FakeWorkOrderStore,
    ScriptedModel,
    agent_client,
    auth,
    fake_jwt,
    final_answer,
    text,
    tool_call,
)

from robofleet_fleet_agent.api.app import APPROVE_PATH, CHAT_PATH, CHAT_STREAM_PATH
from robofleet_fleet_agent.guardrails.fixed_answers import INCOMPLETE_ANSWERS

ALICE = fake_jwt("alice")
ROBOT = "rbt-sim-amr-0005"
PROPOSAL = {"robot_id": ROBOT, "summary": "Runs hot: inspect the cooling.", "priority": "high"}
LONG_ANSWER = "Robot 1 is moving. Robot 2 is idle. Robot 3 is moving."
CUT_ANSWERS = pytest.mark.parametrize(
    "cut_answer",
    [
        [final_answer(LONG_ANSWER), CUT_AT_TOKEN_LIMIT],
        [text(LONG_ANSWER), CUT_AT_TOKEN_LIMIT],
        [CUT_AT_TOKEN_LIMIT],
    ],
    ids=["in the FleetAnswer", "in plain text", "before any text"],
)


def ask(client: Any, message: str, path: str = CHAT_PATH) -> Any:
    return client.post(path, json={"message": message}, headers=auth(ALICE))


def decide(client: Any, interrupt_id: str, decision: str) -> Any:
    body = {"interrupt_id": interrupt_id, "decision": decision}
    return client.post(APPROVE_PATH, json=body, headers=auth(ALICE))


def request_line(logs: io.StringIO, message: str) -> dict[str, Any]:
    lines = [json.loads(line) for line in logs.getvalue().splitlines()]
    found: dict[str, Any] = next(line for line in lines if line["msg"] == message)
    return found


def final_event(body: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(body.split("event: final\ndata: ")[1])
    return data


@CUT_ANSWERS
@pytest.mark.parametrize("path", [CHAT_PATH, CHAT_STREAM_PATH])
def test_a_cut_answer_is_the_fixed_incomplete_answer(
    path: str, cut_answer: list[dict[str, Any]]
) -> None:
    model = ScriptedModel([tool_call("get_fleet_live_state")], cut_answer)
    logs = io.StringIO()
    with agent_client(FakeBackend(tokens=(ALICE,)), model, log_stream=logs) as client:
        response = ask(client, "Describe every robot", path)

    assert response.status_code == 200
    body = response.json() if path == CHAT_PATH else final_event(response.text)
    assert body["answer"] == INCOMPLETE_ANSWERS["en"]
    assert body["refused"] is False
    assert body["tools_used"] == ["get_fleet_live_state"]
    line = request_line(logs, "chat request" if path == CHAT_PATH else "chat stream request")
    assert (line["status"], line["outcome"]) == (200, "incomplete")
    assert line["stop_reason"] == "max_tokens"
    # Two model calls of 100 + 20 tokens: the cut one is counted too.
    assert (line["input_tokens"], line["output_tokens"]) == (200, 40)


@CUT_ANSWERS
def test_the_next_question_works_after_a_cut_answer(
    tmp_path: Path, cut_answer: list[dict[str, Any]]
) -> None:
    model = ScriptedModel(
        [tool_call("get_fleet_live_state")], cut_answer, [final_answer("Robot 4 is charging.")]
    )
    with agent_client(FakeBackend(tokens=(ALICE,)), model, memory_dir=str(tmp_path)) as client:
        assert ask(client, "Describe every robot").status_code == 200
        response = ask(client, "And robot 4?")

    assert response.status_code == 200
    assert response.json()["answer"] == "Robot 4 is charging."
    sent = model.calls[-1]["messages"]
    # What Bedrock requires: alternating roles, no empty message, no tool call without a result
    # (Strands replaces the cut FleetAnswer call by a short text).
    assert [message["role"] for message in sent] == ["user", "assistant"] * 2 + ["user"]
    assert all(message["content"] for message in sent)
    tool_uses = [b["toolUse"]["name"] for m in sent for b in m["content"] if "toolUse" in b]
    assert tool_uses == ["get_fleet_live_state"]


@pytest.mark.parametrize(
    "unfinished",
    [
        [[final_answer(LONG_ANSWER), CUT_AT_TOKEN_LIMIT]],
        [[final_answer(" ")], [final_answer(" ")]],
    ],
    ids=["cut answer", "two blank answers"],
)
@pytest.mark.parametrize(
    ("decision", "store_down", "answer", "label"),
    [
        ("approve", False, "The maintenance work order is approved and recorded.", "approved"),
        (
            "approve",
            True,
            "Decision recorded: no maintenance work order was created.",
            "approved_not_saved",
        ),
        (
            "reject",
            False,
            "Decision recorded: no maintenance work order was created.",
            "rejected",
        ),
    ],
)
def test_an_applied_decision_is_told_even_when_the_answer_is_unfinished(
    tmp_path: Path,
    unfinished: list[list[dict[str, Any]]],
    decision: str,
    store_down: bool,
    answer: str,
    label: str,
) -> None:
    model = ScriptedModel(
        [tool_call("propose_maintenance", PROPOSAL)], *unfinished, [final_answer("Robot 4 is ok.")]
    )
    store = FakeWorkOrderStore()
    store.down = store_down
    created = decision == "approve" and not store_down
    backend = FakeBackend(tokens=(ALICE,))
    backend.roles = {ALICE: "MAINTENANCE_ENGINEER"}
    logs = io.StringIO()
    with agent_client(
        backend, model, memory_dir=str(tmp_path), work_orders=store, log_stream=logs
    ) as client:
        pending = ask(client, "Robot 5 runs hot?").json()["needs_approval"]
        response = decide(client, pending["interrupt_id"], decision)
        later = ask(client, "And robot 4?")

    assert response.status_code == 200
    assert response.json()["answer"] == answer
    assert response.json()["decision_outcome"] == {
        "decision": decision,
        "robot_id": ROBOT,
        "work_order_created": created,
    }
    assert len(store.orders) == int(created)
    assert later.json()["answer"] == "Robot 4 is ok."  # nothing is pending any more
    line = request_line(logs, "approval request")
    assert line["outcome"] == f"{label}_after_error"
    assert line["stage"] == "after_decision:incomplete"
    assert line["output_tokens"] == 20 * len(unfinished)


def test_a_cut_answer_after_a_refused_access_check_consumes_the_proposal(tmp_path: Path) -> None:
    # Nothing was decided (the backend refused the robot), and the run ended on a limit: like any
    # normal end without a decision, no `decision_outcome` and no pending proposal.
    model = ScriptedModel(
        [tool_call("propose_maintenance", PROPOSAL)],
        [final_answer(LONG_ANSWER), CUT_AT_TOKEN_LIMIT],
        [final_answer("Robot 4 is ok.")],
    )
    store = FakeWorkOrderStore()
    backend = FakeBackend(tokens=(ALICE,), role="MAINTENANCE_ENGINEER")
    with agent_client(backend, model, memory_dir=str(tmp_path), work_orders=store) as client:
        pending = ask(client, "Robot 5 runs hot?").json()["needs_approval"]
        backend.forbidden_robots = {ROBOT}
        response = decide(client, pending["interrupt_id"], "reject")
        later = ask(client, "And robot 4?")

    assert response.status_code == 200
    assert response.json()["answer"] == INCOMPLETE_ANSWERS["en"]
    assert "decision_outcome" not in response.json()
    assert store.orders == []
    assert later.status_code == 200

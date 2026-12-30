"""`POST /assistant/v1/chat/stream` through the real app: the event contract, the same checks
and answers as `POST /assistant/v1/chat`, and every error mapping as a `final` event.
Scripted model and fake backend: no network, no AWS."""

import asyncio
import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import BotoCoreError, ClientError
from fleet_agent_fakes import (
    BAD_TOKEN,
    GOOD_TOKEN,
    FakeBackend,
    FakeWorkOrderStore,
    ScriptedModel,
    agent_client,
    auth,
    fake_jwt,
    final_answer,
    tool_call,
)
from strands.interrupt import Interrupt
from strands.types.exceptions import (
    ContextWindowOverflowException,
    EventLoopException,
    ModelThrottledException,
    SnapshotException,
    StorageError,
    StructuredOutputException,
)

from robofleet_fleet_agent.agents.approval_state import ApprovalPendingError
from robofleet_fleet_agent.agents.run_agent import AgentDeadlineExceededError
from robofleet_fleet_agent.api.app import APPROVE_PATH, CHAT_PATH, CHAT_STREAM_PATH
from robofleet_fleet_agent.api.contract.error_mapping import AGENT_RUN_ERRORS
from robofleet_fleet_agent.api.pipeline import chat as chat_route
from robofleet_fleet_agent.api.pipeline import chat_stream
from robofleet_fleet_agent.guardrails.fixed_answers import INCOMPLETE_ANSWERS
from robofleet_fleet_agent.tools.backend.backend_client import (
    BackendAuthError,
    BackendUnavailableError,
)
from robofleet_fleet_agent.tools.sql.propose_maintenance import APPROVAL_INTERRUPT

CID = "6f1c2d3e-0000-4000-8000-0000000000aa"
QUESTION = {"message": "Which robot has the lowest battery?"}
PROPOSAL = {"robot_id": "rbt-sim-amr-0005", "summary": "Inspect the motor.", "priority": "high"}


def parse(body: str) -> tuple[list[tuple[str, dict[str, Any]]], int]:
    """The (event, data) pairs of an SSE body, and the number of `: ping` comments."""
    events: list[tuple[str, dict[str, Any]]] = []
    pings = 0
    for chunk in body.split("\n\n"):
        if chunk == ": ping":
            pings += 1
        elif chunk:
            name, data = chunk.split("\n")
            events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events, pings


def post(client: Any, path: str, body: Any = QUESTION, token: str = GOOD_TOKEN) -> Any:
    return client.post(path, json=body, headers={**auth(token), "X-Correlation-Id": CID})


def two_tools() -> ScriptedModel:
    return ScriptedModel(
        [
            tool_call("get_fleet_live_state"),
            tool_call("get_robot_live_state", {"robot_id": "rbt-sim-amr-0099"}),  # not found
        ],
        [final_answer("Robot 4 has the lowest battery.")],
    )


def test_events_come_in_order_with_the_streaming_headers() -> None:
    with agent_client(FakeBackend(), two_tools()) as client:
        response = post(client, CHAT_STREAM_PATH)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache, no-transform"
    assert response.headers["x-accel-buffering"] == "no"
    assert response.headers["x-correlation-id"] == CID
    events, _ = parse(response.text)
    assert events[:-1] == [
        ("tool", {"id": "tool-1", "name": "get_fleet_live_state", "status": "started"}),
        ("tool", {"id": "tool-2", "name": "get_robot_live_state", "status": "started"}),
        ("tool", {"id": "tool-1", "name": "get_fleet_live_state", "status": "succeeded"}),
        ("tool", {"id": "tool-2", "name": "get_robot_live_state", "status": "failed"}),
    ]
    assert [name for name, _ in events].count("final") == 1
    assert events[-1][0] == "final"


def test_final_equals_the_json_routes_body_for_the_same_script() -> None:
    with agent_client(FakeBackend(), two_tools()) as client:
        json_body = post(client, CHAT_PATH).json()
    with agent_client(FakeBackend(), two_tools()) as client:
        events, _ = parse(post(client, CHAT_STREAM_PATH).text)
    assert events[-1] == ("final", json_body)


def test_no_tool_input_result_text_or_token_appears_in_the_stream() -> None:
    model = ScriptedModel(
        [tool_call("get_robot_live_state", {"robot_id": "rbt-sim-amr-0004"})],
        [final_answer("Charging.")],
    )
    with agent_client(FakeBackend(), model) as client:
        body = post(client, CHAT_STREAM_PATH).text
    events, _ = parse(body)
    tool_data = json.dumps([data for name, data in events if name == "tool"])
    for secret in ("rbt-sim-amr-0004", "12.5", "CHARGING", "input", "content", GOOD_TOKEN):
        assert secret not in tool_data
    assert GOOD_TOKEN not in body
    assert all(set(data) == {"id", "name", "status"} for name, data in events if name == "tool")


def test_a_limit_gives_the_fixed_incomplete_final_never_partial_text() -> None:
    call = [tool_call("get_robot_live_state", {"robot_id": "rbt-sim-amr-0001"})]
    model = ScriptedModel(*[call] * 9)
    with agent_client(FakeBackend(), model) as client:
        events, _ = parse(post(client, CHAT_STREAM_PATH).text)
    assert events[-1][1]["answer"] == INCOMPLETE_ANSWERS["en"]
    assert len(model.calls) == 8


def test_the_deadline_gives_a_504_final_event() -> None:
    model = ScriptedModel([final_answer("late")], delay_s=3.0)
    with agent_client(FakeBackend(), model, overall_timeout_s=2.5) as client:
        response = post(client, CHAT_STREAM_PATH)
    assert response.status_code == 200
    events, _ = parse(response.text)
    assert events == [("final", events[-1][1])]
    final = events[-1][1]
    assert final["status"] == "error"
    assert final["problem"]["status"] == 504
    assert final["problem"]["title"] == "Gateway Timeout"


def test_a_ping_is_sent_while_the_agent_works(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_stream, "PING_INTERVAL_S", 0.05)
    model = ScriptedModel([final_answer("ok")], delay_s=0.4)
    with agent_client(FakeBackend(), model) as client:
        _, pings = parse(post(client, CHAT_STREAM_PATH).text)
    assert pings >= 2


def test_one_log_line_per_streamed_request() -> None:
    logs = io.StringIO()
    with agent_client(FakeBackend(), two_tools(), log_stream=logs) as client:
        post(client, CHAT_STREAM_PATH)
    lines = [json.loads(line) for line in logs.getvalue().splitlines()]
    request_lines = [line for line in lines if line["msg"] == "chat stream request"]
    assert len(request_lines) == 1
    assert request_lines[0]["outcome"] == "answered"
    # `get_robot_live_state` failed (unknown robot): it gave no data.
    assert request_lines[0]["tools_used"] == ["get_fleet_live_state"]
    assert request_lines[0]["correlation_id"] == CID


# --- before the stream opens: the same HTTP answers as /chat -------------------------------


def _without_instance(body: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in body.items() if key != "instance"}


@pytest.mark.parametrize(
    ("body", "token"),
    [
        (QUESTION, BAD_TOKEN),  # 401: the backend refuses the token
        ({"message": "x" * 70_000}, GOOD_TOKEN),  # 413
        ({"message": "hi", "secret_field": "x"}, GOOD_TOKEN),  # 422
        ({"message": "Stop robot 3 now"}, GOOD_TOKEN),  # 200: the pre-check refusal
    ],
)
def test_pre_stream_answers_are_the_json_routes(body: Any, token: str) -> None:
    answers = []
    for path in (CHAT_PATH, CHAT_STREAM_PATH):
        with agent_client(FakeBackend(), ScriptedModel()) as client:
            answers.append(post(client, path, body, token))
    chat, stream = answers
    assert stream.status_code == chat.status_code
    assert stream.headers["content-type"] == chat.headers["content-type"]
    assert _without_instance(stream.json()) == _without_instance(chat.json())


def test_a_missing_token_and_the_rate_limit_are_the_json_routes() -> None:
    with agent_client(FakeBackend(), ScriptedModel([final_answer("ok")]), rate_limit=1) as client:
        missing = client.post(CHAT_STREAM_PATH, json=QUESTION)
        assert post(client, CHAT_STREAM_PATH).status_code == 200
        limited = post(client, CHAT_STREAM_PATH)
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"
    assert limited.status_code == 429
    assert limited.headers["retry-after"]


def test_without_aws_credentials_the_stream_route_is_503() -> None:
    with agent_client(FakeBackend(), None) as client:
        response = post(client, CHAT_STREAM_PATH)
    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"


def test_a_streamed_proposal_is_in_final_then_409_then_decidable(tmp_path: Path) -> None:
    alice = fake_jwt("alice")
    model = ScriptedModel(
        [tool_call("propose_maintenance", PROPOSAL)], [final_answer("No work order.")]
    )
    backend = FakeBackend(tokens=(alice,), role="MAINTENANCE_ENGINEER")
    store = FakeWorkOrderStore()
    with agent_client(backend, model, memory_dir=str(tmp_path), work_orders=store) as client:
        first = post(client, CHAT_STREAM_PATH, token=alice)
        events, _ = parse(first.text)
        pending = events[-1][1]["needs_approval"]
        blocked_json = post(client, CHAT_PATH, token=alice)
        blocked_stream = post(client, CHAT_STREAM_PATH, token=alice)
        decision = {"interrupt_id": pending["interrupt_id"], "decision": "reject"}
        decided = post(client, APPROVE_PATH, decision, token=alice)
    assert events[0] == (
        "tool",
        {"id": "tool-1", "name": "propose_maintenance", "status": "started"},
    )
    assert pending["robot_id"] == PROPOSAL["robot_id"]
    assert blocked_stream.status_code == blocked_json.status_code == 409
    assert _without_instance(blocked_stream.json()) == _without_instance(blocked_json.json())
    assert blocked_stream.json()["needs_approval"]["interrupt_id"] == pending["interrupt_id"]
    assert decided.status_code == 200  # the unchanged approve route resumes it
    assert decided.json()["decision_outcome"]["decision"] == "reject"


# --- after the stream opened: every mapping of error_mapping.py as a final event -------------

ERROR_CASES: list[Exception] = [
    ApprovalPendingError(
        Interrupt(id="v1:tool_call:x:y", name=APPROVAL_INTERRUPT, reason=PROPOSAL)
    ),
    BackendAuthError("refused"),
    BackendUnavailableError("down"),
    StorageError("disk"),
    SnapshotException("bad"),
    AgentDeadlineExceededError(),
    ModelThrottledException("throttled"),
    EventLoopException(RuntimeError("loop")),
    StructuredOutputException("no answer"),
    ContextWindowOverflowException("too long"),
    BotoCoreError(),
    ClientError({"Error": {"Code": "ValidationException", "Message": "m"}}, "ConverseStream"),
    RuntimeError("unexpected: a generic 500"),
]


def test_the_table_covers_every_mapped_exception() -> None:
    for error_class in AGENT_RUN_ERRORS:
        assert any(isinstance(case, error_class) for case in ERROR_CASES), error_class


def _failing_run(error: Exception) -> Callable[..., Any]:
    async def run(*_: Any, on_event: Any = None, **__: Any) -> Any:
        if on_event is not None:
            on_event({"init_event_loop": True})  # the stream opens, then the run fails
        raise error

    return run


@pytest.mark.parametrize("error", ERROR_CASES, ids=lambda error: type(error).__name__)
def test_each_error_after_the_stream_opened_is_the_json_routes_problem(
    error: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_route, "run_fleet_agent", _failing_run(error))
    with agent_client(FakeBackend(), ScriptedModel()) as client:
        chat = post(client, CHAT_PATH)
        stream = post(client, CHAT_STREAM_PATH)
    assert chat.status_code >= 400
    assert stream.status_code == 200
    events, _ = parse(stream.text)
    assert len(events) == 1
    name, final = events[0]
    assert name == "final"
    assert final["status"] == "error"
    assert _without_instance(final["problem"]) == _without_instance(chat.json())
    assert final["problem"]["instance"] == CHAT_STREAM_PATH


def test_the_overall_deadline_after_the_stream_opened_is_504(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def slow_run(*_: Any, on_event: Any = None, **__: Any) -> Any:
        if on_event is not None:
            on_event({"init_event_loop": True})
        await asyncio.sleep(5)

    monkeypatch.setattr(chat_route, "run_fleet_agent", slow_run)
    with agent_client(FakeBackend(), ScriptedModel(), overall_timeout_s=0.3) as client:
        chat = post(client, CHAT_PATH)
        events, _ = parse(post(client, CHAT_STREAM_PATH).text)
    assert chat.status_code == 504
    assert _without_instance(events[-1][1]["problem"]) == _without_instance(chat.json())

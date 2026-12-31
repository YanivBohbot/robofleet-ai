"""The streaming route's allow-list mapper (`api/contract/stream_events.py`), on hand-made
Strands events shaped like strands 1.70.0's `ModelMessageEvent` and `ToolResultMessageEvent`,
and the `client_disconnected` log label (`api/routes/ask_question.py`)."""

import json
from typing import Any

from fastapi.responses import JSONResponse

from robofleet_fleet_agent.agent.structured_output.agent_answer import AgentAnswer
from robofleet_fleet_agent.api.contract.stream_events import ToolProgress, final_data, sse
from robofleet_fleet_agent.api.routes.ask_question import _result_kind

ALLOWED = frozenset({"get_fleet_live_state", "get_robot_live_state"})


def assistant(*uses: tuple[str, str]) -> dict[str, Any]:
    blocks = [
        {"toolUse": {"toolUseId": use_id, "name": name, "input": {"robot_id": "SECRET-INPUT"}}}
        for use_id, name in uses
    ]
    return {"message": {"role": "assistant", "content": [{"text": "SECRET-TEXT"}, *blocks]}}


def results(*items: tuple[str, str]) -> dict[str, Any]:
    blocks = [
        {"toolResult": {"toolUseId": use_id, "status": status, "content": [{"text": "SECRET"}]}}
        for use_id, status in items
    ]
    return {"message": {"role": "user", "content": blocks}}


def test_a_tool_call_gives_started_then_its_status() -> None:
    progress = ToolProgress(ALLOWED)
    started = progress.read(
        assistant(("a1", "get_fleet_live_state"), ("a2", "get_robot_live_state"))
    )
    ended = progress.read(results(("a1", "success"), ("a2", "error")))
    assert started == [
        {"id": "tool-1", "name": "get_fleet_live_state", "status": "started"},
        {"id": "tool-2", "name": "get_robot_live_state", "status": "started"},
    ]
    assert ended == [
        {"id": "tool-1", "name": "get_fleet_live_state", "status": "succeeded"},
        {"id": "tool-2", "name": "get_robot_live_state", "status": "failed"},
    ]


def test_unknown_names_the_answer_tool_and_unstarted_results_are_dropped() -> None:
    progress = ToolProgress(ALLOWED)
    assert progress.read(assistant(("b1", "FleetAnswer"), ("b2", "move_robot"))) == []
    assert progress.read(results(("b1", "success"), ("b2", "error"), ("zz", "success"))) == []


def test_a_repeated_event_is_reported_once() -> None:
    progress = ToolProgress(ALLOWED)
    assert len(progress.read(assistant(("c1", "get_fleet_live_state")))) == 1
    assert progress.read(assistant(("c1", "get_fleet_live_state"))) == []
    assert len(progress.read(results(("c1", "success")))) == 1
    assert progress.read(results(("c1", "success"))) == []


def test_other_events_give_nothing() -> None:
    progress = ToolProgress(ALLOWED)
    for event in (
        {"init_event_loop": True},
        {"data": "SECRET-TEXT", "delta": {"text": "SECRET-TEXT"}},
        {"current_tool_use": {"toolUseId": "d1", "name": "get_fleet_live_state", "input": "{"}},
        {"message": "not a message"},
    ):
        assert progress.read(event) == []


def test_an_sse_event_is_one_data_line_even_with_newlines() -> None:
    encoded = sse("final", {"answer": "line 1\nline 2"}).decode()
    assert encoded == 'event: final\ndata: {"answer": "line 1\\nline 2"}\n\n'


def test_final_data_is_the_body_or_the_nested_problem() -> None:
    ok = JSONResponse({"answer": "a", "refused": False})
    problem = JSONResponse({"type": "about:blank", "status": 503}, status_code=503)
    assert final_data(ok) == {"answer": "a", "refused": False}
    assert final_data(problem) == {
        "status": "error",
        "problem": {"type": "about:blank", "status": 503},
    }
    assert json.dumps(final_data(problem))  # JSON-serialisable


def _answer(stop_reason: str, *, complete: bool = False) -> AgentAnswer:
    return AgentAnswer("fixed", False, [], complete, stop_reason, 0, 0, None, None)


def test_only_a_cancelled_streamed_run_is_a_client_disconnect() -> None:
    # Disconnect, then the timer: the run ends "cancelled" without a 504.
    assert _result_kind(_answer("cancelled"), streamed=True) == "client_disconnected"
    # Timer, then a natural end (a limit): not a disconnect, even though the signal is set.
    assert _result_kind(_answer("limit_turns"), streamed=True) == "incomplete"
    assert _result_kind(_answer("end_turn", complete=True), streamed=True) == "answered"
    assert _result_kind(_answer("cancelled"), streamed=False) == "incomplete"  # JSON route

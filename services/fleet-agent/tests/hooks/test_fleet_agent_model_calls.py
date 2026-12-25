"""The model-call log: one JSON line per model call, with its numbers and never its text."""

import io
import json
from typing import Any

import pytest
from fleet_agent_fakes import (
    GOOD_TOKEN,
    FakeBackend,
    ScriptedModel,
    agent_client,
    auth,
    final_answer,
    run_agent,
    tool_call,
)
from strands.types.exceptions import ModelThrottledException

from robofleet_fleet_agent.agents.run_agent import AgentDeadlineExceededError
from robofleet_fleet_agent.config.json_logs import configure_logging

ROBOT = "rbt-sim-amr-0003"
SECRET = "text-of-the-exception"
TOKEN_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


@pytest.fixture
def logs() -> io.StringIO:
    stream = io.StringIO()
    configure_logging(stream=stream)
    return stream


def lines_of(logs: io.StringIO, msg: str) -> list[dict[str, Any]]:
    lines = [json.loads(line) for line in logs.getvalue().splitlines()]
    return [line for line in lines if line["msg"] == msg]


def model_calls(logs: io.StringIO) -> list[dict[str, Any]]:
    return lines_of(logs, "model call")


class GrowingModel(ScriptedModel):
    """Call number n uses n * 100 input tokens and n * 10 output tokens."""

    async def stream(self, *args: Any, **kwargs: Any) -> Any:
        number = len(self.calls) + 1
        self.usage = (number * 100, number * 10)
        async for event in super().stream(*args, **kwargs):
            yield event


def test_one_line_per_model_call_with_its_own_tokens(logs: io.StringIO) -> None:
    model = GrowingModel(
        [tool_call("get_robot_live_state", {"robot_id": ROBOT})],
        [final_answer("ok")],
        cache_usage=(7, 3),
    )
    _, request = run_agent(model)
    first, second = model_calls(logs)
    assert [first[field] for field in TOKEN_FIELDS] == [100, 10, 7, 3]
    assert [second[field] for field in TOKEN_FIELDS] == [200, 20, 7, 3]
    for line in (first, second):
        assert line["stop_reason"] == "tool_use"
        assert line["attempt_count"] == 1
        assert line["error_class"] is None
        assert line["duration_ms"] >= 0
        assert line["correlation_id"] == request.correlation_id


def test_the_calls_add_up_to_the_request_line() -> None:
    logs = io.StringIO()
    model = GrowingModel([tool_call("get_fleet_live_state")], [final_answer("ok")])
    with agent_client(FakeBackend(), model, log_stream=logs) as client:
        client.post("/assistant/v1/chat", json={"message": "Fleet?"}, headers=auth())
    [request_line] = lines_of(logs, "chat request")
    calls = model_calls(logs)
    assert len(calls) == 2
    for field in ("input_tokens", "output_tokens"):
        assert sum(line[field] for line in calls) == request_line[field]
    assert {line["correlation_id"] for line in calls} == {request_line["correlation_id"]}


def test_a_call_without_cache_use_logs_null_cache_tokens(logs: io.StringIO) -> None:
    run_agent(ScriptedModel([final_answer("ok")]))
    [line] = model_calls(logs)
    assert line["cache_read_tokens"] is None
    assert line["cache_write_tokens"] is None


def test_a_failed_call_is_logged_with_its_error_class(logs: io.StringIO) -> None:
    with pytest.raises(ValueError, match=SECRET):
        run_agent(ScriptedModel(error=ValueError(SECRET)))
    [line] = model_calls(logs)
    assert line["error_class"] == "ValueError"
    assert line["stop_reason"] is None
    assert [line[field] for field in TOKEN_FIELDS] == [None] * 4
    assert line["duration_ms"] >= 0
    assert SECRET not in logs.getvalue()


def test_a_throttled_call_then_a_success_are_two_lines(logs: io.StringIO) -> None:
    throttled = ModelThrottledException(SECRET)
    model = ScriptedModel([final_answer("ok")], first_errors=[throttled])
    answer, _ = run_agent(model)
    assert answer.answer == "ok"
    first, second = model_calls(logs)
    assert (first["attempt_count"], first["error_class"]) == (1, "ModelThrottledException")
    assert (second["attempt_count"], second["error_class"]) == (2, None)
    assert second["input_tokens"] == 100
    # The retry strategy waits 1 s between the two: neither call may count that pause.
    assert first["duration_ms"] < 500
    assert second["duration_ms"] < 500
    assert SECRET not in logs.getvalue()


def test_a_call_ended_by_the_deadline_is_logged_as_cancelled(logs: io.StringIO) -> None:
    with pytest.raises(AgentDeadlineExceededError):
        run_agent(ScriptedModel([final_answer("late")], delay_s=0.4), deadline_s=0.1)
    [line] = model_calls(logs)
    assert line["stop_reason"] == "cancelled"
    assert line["error_class"] is None
    assert line["duration_ms"] >= 300  # it is the call that is timed


def test_no_text_reaches_the_logs(logs: io.StringIO) -> None:
    model = ScriptedModel(
        [tool_call("get_robot_live_state", {"robot_id": ROBOT})], [final_answer("private answer")]
    )
    run_agent(model, message="private question")
    assert len(model_calls(logs)) == 2
    text = logs.getvalue()
    for leaked in ("private question", "private answer", ROBOT, "battery_percentage", GOOD_TOKEN):
        assert leaked not in text

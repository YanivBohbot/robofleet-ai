"""The telemetry-trend tool through the agent: clamping, validation, the caller's access check,
outages as data."""

import json

import pytest
from fleet_agent_fakes import (
    FakeBackend,
    FakeTelemetrySource,
    ScriptedModel,
    final_answer,
    run_agent,
    tool_call,
)

from robofleet_fleet_agent.tools.backend.backend_client import BackendAuthError


def test_the_trend_is_wrapped_data_with_the_window_clamped() -> None:
    source = FakeTelemetrySource()
    model = ScriptedModel(
        [tool_call("get_telemetry_trend", {"robot_id": "rbt-sim-amr-0002", "minutes": 120})],
        [final_answer("Battery drops 1 % per minute.")],
    )
    answer, _ = run_agent(model, telemetry=source)
    assert answer.tools_used == ["get_telemetry_trend"]
    assert source.calls == [("rbt-sim-amr-0002", 15)]
    result = model.tool_results()[0]
    assert result.startswith('<tool_data source="kafka robot.telemetry.v1">')
    body = json.loads(result.split("\n")[1])
    assert body["trend"]["battery_percentage"]["change_per_minute"] == -1.0
    assert body["partial_window"] is False


def test_an_invalid_robot_id_never_reaches_kafka() -> None:
    source = FakeTelemetrySource()
    model = ScriptedModel(
        [tool_call("get_telemetry_trend", {"robot_id": "../../etc"})], [final_answer("invalid")]
    )
    run_agent(model, telemetry=source)
    assert source.calls == []
    assert "invalid robot_id format" in model.tool_results()[0]


def test_a_kafka_outage_is_data_not_a_failure() -> None:
    source = FakeTelemetrySource()
    source.down = True
    model = ScriptedModel(
        [tool_call("get_telemetry_trend", {"robot_id": "rbt-sim-amr-0002"})],
        [final_answer("unavailable")],
    )
    answer, request = run_agent(model, telemetry=source)
    assert answer.complete
    assert request.failure is None
    result = model.tool_results()[0]
    assert "unavailable right now" in result
    assert "KafkaConnectionError" not in result


def test_a_robot_the_caller_may_not_see_is_never_read_from_kafka() -> None:
    backend = FakeBackend()
    backend.forbidden_robots = {"rbt-sim-amr-0002"}
    source = FakeTelemetrySource()
    model = ScriptedModel(
        [tool_call("get_telemetry_trend", {"robot_id": "rbt-sim-amr-0002"})],
        [final_answer("forbidden")],
    )
    answer, request = run_agent(model, backend, telemetry=source)
    assert source.calls == []
    assert "forbidden" in model.tool_results()[0]
    assert answer.complete
    assert request.failure is None


def test_an_unregistered_robot_is_never_read_from_kafka() -> None:
    source = FakeTelemetrySource()
    model = ScriptedModel(
        [tool_call("get_telemetry_trend", {"robot_id": "rbt-sim-amr-0099"})],
        [final_answer("not found")],
    )
    run_agent(model, telemetry=source)
    assert source.calls == []
    assert "robot not found" in model.tool_results()[0]


def test_a_refused_token_during_the_access_check_stops_the_request() -> None:
    backend = FakeBackend()
    backend.refuse_after_token_check = True  # 401 on every call after the token check
    source = FakeTelemetrySource()
    model = ScriptedModel(
        [tool_call("get_telemetry_trend", {"robot_id": "rbt-sim-amr-0002"})],
        [final_answer("never reached")],
    )
    with pytest.raises(BackendAuthError):  # the API turns it into a 401
        run_agent(model, backend, telemetry=source)
    assert source.calls == []

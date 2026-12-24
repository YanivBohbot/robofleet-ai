"""The maintenance-history tool through the agent: validation, the caller's access check,
clamping, outages as data."""

import json

import pytest
from fleet_agent_fakes import (
    GOOD_TOKEN,
    FakeBackend,
    FakeMaintenanceStore,
    ScriptedModel,
    final_answer,
    run_agent,
    tool_call,
)

from robofleet_fleet_agent.tools.backend.backend_client import BackendUnavailableError


def _tool_result(model: ScriptedModel) -> str:
    results = model.tool_results()
    assert results, "the tool did not run"
    return results[0]


def test_the_history_is_returned_as_wrapped_demo_data() -> None:
    store = FakeMaintenanceStore()
    model = ScriptedModel(
        [tool_call("get_maintenance_history", {"robot_id": "RBT-SIM-AMR-0002"})],
        [final_answer("Battery replaced on 2026-10-20.")],
    )
    answer, _request = run_agent(model, maintenance=store)
    assert answer.tools_used == ["get_maintenance_history"]
    assert store.calls == [("rbt-sim-amr-0002", 10)]  # normalized id, default limit
    result = _tool_result(model)
    assert result.startswith('<tool_data source="fleet_agent.maintenance_event">')
    body = json.loads(result.split("\n")[1])
    assert [event["kind"] for event in body["events"]] == ["inspection", "battery_replacement"]
    assert [event["demo_data"] for event in body["events"]] == [True, True]  # the rows' column


def test_the_access_check_uses_the_callers_token_before_the_query() -> None:
    backend = FakeBackend()
    model = ScriptedModel(
        [tool_call("get_maintenance_history", {"robot_id": "rbt-sim-amr-0002"})],
        [final_answer("ok")],
    )
    run_agent(model, backend, maintenance=FakeMaintenanceStore())
    checks = [r for r in backend.requests if r.url.path == "/api/v1/robots/rbt-sim-amr-0002"]
    assert len(checks) == 1
    assert checks[0].headers["authorization"] == f"Bearer {GOOD_TOKEN}"
    assert GOOD_TOKEN not in model.seen()


def test_a_robot_the_caller_may_not_see_is_never_queried() -> None:
    backend = FakeBackend()
    backend.forbidden_robots = {"rbt-sim-amr-0002"}
    store = FakeMaintenanceStore()
    model = ScriptedModel(
        [tool_call("get_maintenance_history", {"robot_id": "rbt-sim-amr-0002"})],
        [final_answer("forbidden")],
    )
    answer, request = run_agent(model, backend, maintenance=store)
    assert store.calls == []
    assert "forbidden" in _tool_result(model)
    assert "Fictional demo record" not in model.seen()
    assert answer.complete
    assert request.failure is None  # a 403 is data, never a 401 or 503 of the whole request


def test_an_unregistered_robot_is_never_queried() -> None:
    store = FakeMaintenanceStore()
    model = ScriptedModel(
        [tool_call("get_maintenance_history", {"robot_id": "rbt-sim-amr-0099"})],
        [final_answer("not found")],
    )
    run_agent(model, maintenance=store)
    assert store.calls == []
    assert "robot not found" in _tool_result(model)


def test_a_backend_outage_during_the_access_check_stops_the_request() -> None:
    backend = FakeBackend()
    backend.down = True
    store = FakeMaintenanceStore()
    model = ScriptedModel(
        [tool_call("get_maintenance_history", {"robot_id": "rbt-sim-amr-0002"})],
        [final_answer("never reached")],
    )
    # The run stops and re-raises the failure; the API turns it into a 503.
    with pytest.raises(BackendUnavailableError):
        run_agent(model, backend, maintenance=store)
    assert store.calls == []  # fails closed


def test_the_limit_is_clamped() -> None:
    store = FakeMaintenanceStore()
    model = ScriptedModel(
        [tool_call("get_maintenance_history", {"robot_id": "rbt-sim-amr-0002", "limit": 500})],
        [final_answer("ok")],
    )
    run_agent(model, maintenance=store)
    assert store.calls == [("rbt-sim-amr-0002", 20)]


def test_an_invalid_robot_id_never_reaches_the_database() -> None:
    store = FakeMaintenanceStore()
    model = ScriptedModel(
        [tool_call("get_maintenance_history", {"robot_id": "x'; DROP TABLE robots; --"})],
        [final_answer("invalid id")],
    )
    run_agent(model, maintenance=store)
    assert store.calls == []
    assert "invalid robot_id format" in _tool_result(model)


def test_a_database_outage_is_data_not_a_failure() -> None:
    store = FakeMaintenanceStore()
    store.down = True
    model = ScriptedModel(
        [tool_call("get_maintenance_history", {"robot_id": "rbt-sim-amr-0002"})],
        [final_answer("history unavailable")],
    )
    answer, request = run_agent(model, maintenance=store)
    assert answer.complete
    assert request.failure is None
    result = _tool_result(model)
    assert "unavailable right now" in result
    assert "OperationalError" not in result


def test_without_a_database_url_the_tool_says_so() -> None:
    model = ScriptedModel(
        [tool_call("get_maintenance_history", {"robot_id": "rbt-sim-amr-0002"})],
        [final_answer("not configured")],
    )
    run_agent(model, without_maintenance=True)
    assert "not configured" in _tool_result(model)

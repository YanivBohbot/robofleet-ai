"""The tool registry: six read-only tools, and schemas that never expose the context."""

import json

from robofleet_fleet_agent.agent.tools.tool_list import ALL_TOOLS, ALLOWED_TOOL_NAMES


def test_the_allow_list_is_exactly_the_six_read_only_tools() -> None:
    assert {
        "get_fleet_live_state",
        "get_robot_live_state",
        "list_registered_robots",
        "get_maintenance_watchlist",
        "get_maintenance_history",
        "get_telemetry_trend",
    } == ALLOWED_TOOL_NAMES


def test_no_schema_exposes_the_tool_context_or_a_token() -> None:
    for tool in ALL_TOOLS:
        schema = json.dumps(tool.tool_spec["inputSchema"])
        assert "tool_context" not in schema
        assert "token" not in schema.lower()
        assert tool.tool_spec["description"]


def test_the_backend_client_only_has_get_calls() -> None:
    import inspect

    from robofleet_fleet_agent.agent.tools.backend import backend_client

    source = inspect.getsource(backend_client)
    for verb in (".post(", ".put(", ".patch(", ".delete(", ".request("):
        assert verb not in source

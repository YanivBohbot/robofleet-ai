"""The maintenance watchlist rules (display thresholds of the simulated fleet)."""

import pytest
from fleet_agent_fakes import live_item

from robofleet_fleet_agent.agent.tools.backend.clean_backend_records import sanitize_live_state
from robofleet_fleet_agent.agent.tools.backend.maintenance_watchlist import watch_reasons, watchlist


def _robot(**overrides: object) -> dict[str, object]:
    clean = sanitize_live_state(live_item("rbt-sim-amr-0001", **overrides))
    assert clean is not None
    return clean


@pytest.mark.parametrize(
    ("overrides", "reasons"),
    [
        ({}, []),
        ({"battery_percentage": 14.9}, ["battery_critical"]),
        ({"battery_percentage": 15.0}, ["battery_low"]),
        ({"battery_percentage": 29.9}, ["battery_low"]),
        ({"battery_percentage": 30.0}, []),
        ({"temperature_c": 44.9}, []),
        ({"temperature_c": 45.0}, ["temperature_warning"]),
        ({"temperature_c": 60.0}, ["temperature_critical"]),
        ({"operational_status": "ERROR"}, ["status_error"]),
        ({"operational_status": "EMERGENCY_STOPPED"}, ["status_emergency_stopped"]),
        ({"operational_status": "MAINTENANCE"}, ["status_maintenance"]),
        ({"connectivity": "OFFLINE"}, ["connectivity_offline"]),
        ({"connectivity": "STALE"}, ["connectivity_stale"]),
        ({"battery_percentage": None, "temperature_c": None}, []),
    ],
)
def test_each_rule(overrides: dict[str, object], reasons: list[str]) -> None:
    assert watch_reasons(_robot(**overrides)) == reasons


def test_critical_robots_come_first_then_by_id() -> None:
    robots = [
        sanitize_live_state(live_item("rbt-sim-amr-0003", temperature_c=50.0)),
        sanitize_live_state(live_item("rbt-sim-amr-0002", battery_percentage=5.0)),
        sanitize_live_state(live_item("rbt-sim-amr-0001")),
        sanitize_live_state(live_item("rbt-sim-amr-0000", connectivity="STALE")),
    ]
    entries = watchlist([robot for robot in robots if robot is not None])
    assert [(e["robot_id"], e["severity"]) for e in entries] == [
        ("rbt-sim-amr-0002", "critical"),
        ("rbt-sim-amr-0000", "warning"),
        ("rbt-sim-amr-0003", "warning"),
    ]

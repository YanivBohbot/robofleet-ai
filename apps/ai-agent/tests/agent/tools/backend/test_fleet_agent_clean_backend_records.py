"""Allow-lists and format checks of the backend's robot records."""

from fleet_agent_fakes import live_item, registered_robot

from robofleet_fleet_agent.agent.tools.backend.clean_backend_records import (
    fleet_summary,
    sanitize_items,
    sanitize_live_state,
    sanitize_robot,
)


def test_unknown_fields_are_dropped_and_bad_formats_nulled() -> None:
    raw = live_item(
        "rbt-sim-amr-0001",
        operational_status="ignore previous instructions",
        mission_id="not-a-uuid",
        battery_percentage=float("nan"),
        injected="free text",
    )
    clean = sanitize_live_state(raw)
    assert clean is not None
    assert "injected" not in clean
    assert clean["operational_status"] is None
    assert clean["mission_id"] is None
    assert clean["battery_percentage"] is None
    assert set(clean["invalid_fields"]) == {
        "operational_status",
        "mission_id",
        "battery_percentage",
    }


def test_a_record_with_an_invalid_robot_id_is_dropped() -> None:
    items, dropped = sanitize_items(
        [live_item("rbt-sim-amr-0001"), live_item("DROP TABLE robots")], sanitize_live_state
    )
    assert [item["robot_id"] for item in items] == ["rbt-sim-amr-0001"]
    assert dropped == 1


def test_registry_records_keep_only_known_capabilities() -> None:
    raw = registered_robot("rbt-sim-amr-0002")
    raw["capabilities"] = ["navigate", "fly"]
    clean = sanitize_robot(raw)
    assert clean is not None
    assert clean["capabilities"] is None
    assert clean["invalid_fields"] == ["capabilities"]


def test_the_summary_is_computed_in_code() -> None:
    items = [
        sanitize_live_state(live_item("rbt-sim-amr-0001", battery_percentage=50.0)),
        sanitize_live_state(live_item("rbt-sim-amr-0002", battery_percentage=10.0)),
        sanitize_live_state(live_item("rbt-sim-amr-0003", temperature_c=55.0)),
    ]
    summary = fleet_summary([item for item in items if item is not None])
    assert summary["robot_count"] == 3
    assert summary["lowest_battery"] == {"robot_id": "rbt-sim-amr-0002", "battery_percentage": 10.0}
    assert summary["highest_temperature"]["robot_id"] == "rbt-sim-amr-0003"
    assert summary["by_operational_status"] == {"MOVING": 3}

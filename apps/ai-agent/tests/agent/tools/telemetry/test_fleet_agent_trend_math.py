"""Trend numbers computed in code, never by the model."""

from robofleet_fleet_agent.agent.tools.data_sources import TelemetrySample
from robofleet_fleet_agent.agent.tools.telemetry.trend_math import summarize_trend


def test_an_empty_window() -> None:
    assert summarize_trend([]) == {
        "sample_count": 0,
        "window_covered_s": 0.0,
        "battery_percentage": None,
        "temperature_c": None,
        "operational_status_counts": {},
    }


def test_changes_and_rates_over_two_minutes() -> None:
    samples = [
        TelemetrySample(0, 60.0, 30.0, "MOVING"),
        TelemetrySample(60_000, 59.0, None, "MOVING"),
        TelemetrySample(120_000, 57.0, 34.0, None),
    ]
    trend = summarize_trend(samples)
    assert trend["sample_count"] == 3
    assert trend["window_covered_s"] == 120.0
    assert trend["battery_percentage"] == {
        "first": 60.0,
        "last": 57.0,
        "min": 57.0,
        "max": 60.0,
        "change": -3.0,
        "change_per_minute": -1.5,
        "samples": 3,
    }
    assert trend["temperature_c"]["samples"] == 2
    assert trend["temperature_c"]["change_per_minute"] == 2.0
    assert trend["operational_status_counts"] == {"MOVING": 2, "UNKNOWN": 1}


def test_a_single_point_has_no_rate() -> None:
    trend = summarize_trend([TelemetrySample(5, 50.0, 40.0, "IDLE")])
    assert trend["battery_percentage"]["change_per_minute"] is None

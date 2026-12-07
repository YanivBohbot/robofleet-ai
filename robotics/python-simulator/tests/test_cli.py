"""The command line runs a scenario and prints one JSON event per line."""

import json
from pathlib import Path

import pytest

from robofleet_simulator.__main__ import main

SCENARIO = Path(__file__).resolve().parents[1] / "scenarios" / "warehouse-1.yaml"


def test_cli_prints_json_lines_and_a_summary(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(SCENARIO), "--duration-s", "2", "--real-time-factor", "0"]) == 0
    out, err = capsys.readouterr()
    lines = out.splitlines()
    # 5 robots x (4 telemetry + 2 heartbeats) in 2 s.
    assert len(lines) == 30
    assert {json.loads(line)["event_type"] for line in lines} == {
        "robot.telemetry.received",
        "robot.heartbeat.received",
    }
    assert "emitted=30 dropped=0" in err

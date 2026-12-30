"""The command line: stdout mode prints JSON lines; kafka mode registers then publishes."""

import json
from pathlib import Path
from typing import Any

import pytest

from robofleet_simulator import __main__ as cli
from robofleet_simulator.__main__ import main
from robofleet_simulator.engine import RunStats
from robofleet_simulator.kafka_sink import KafkaDeliveryError
from robofleet_simulator.registration import RegisteredRobot, RobotConflictError
from robofleet_simulator.run_with_kafka import KafkaRunReport

SCENARIO = Path(__file__).resolve().parents[1] / "scenarios" / "warehouse-1.yaml"
PASSWORD = "test-only-simulator-pw"
KAFKA_ARGS = [str(SCENARIO), "--duration-s", "2", "--real-time-factor", "0", "--sink", "kafka"]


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


def test_an_unknown_sink_is_a_usage_error() -> None:
    with pytest.raises(SystemExit) as caught:
        main([str(SCENARIO), "--sink", "carrier-pigeon"])
    assert caught.value.code == 2


def test_kafka_mode_without_a_password_exits_before_any_io(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SIM_API_PASSWORD", raising=False)

    async def must_not_run(*args: Any, **kwargs: Any) -> KafkaRunReport:
        raise AssertionError("kafka mode must not start without its configuration")

    monkeypatch.setattr(cli, "run_kafka_mode", must_not_run)
    assert main(KAFKA_ARGS) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert err.strip().splitlines() == [
        "robofleet-sim: error: SIM_API_PASSWORD is required with --sink kafka "
        "(the simulator service account password; see .env.example)"
    ]


@pytest.mark.parametrize(
    "error",
    [
        RobotConflictError(
            "robot rbt-sim-amr-0001 is already registered with different attributes"
        ),
        KafkaDeliveryError("1 message(s) failed delivery, 0 message(s) undelivered"),
    ],
)
def test_kafka_mode_failures_exit_1_with_one_clear_line(
    error: Exception, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SIM_API_PASSWORD", PASSWORD)

    async def failing(*args: Any, **kwargs: Any) -> KafkaRunReport:
        raise error

    monkeypatch.setattr(cli, "run_kafka_mode", failing)
    assert main(KAFKA_ARGS) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err.strip().splitlines() == [f"robofleet-sim: error: {error}"]
    assert PASSWORD not in err


def test_kafka_mode_success_prints_the_summary(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SIM_API_PASSWORD", PASSWORD)
    seen: dict[str, Any] = {}

    async def fake_run(scenario: Any, config: Any, **kwargs: Any) -> KafkaRunReport:
        seen.update(kwargs, config=config)
        return KafkaRunReport(
            stats=RunStats(steps=40, emitted=30, dropped=0),
            registered=[RegisteredRobot("rbt-sim-amr-0001", created=True)],
            delivered=30,
        )

    monkeypatch.setattr(cli, "run_kafka_mode", fake_run)
    assert main([*KAFKA_ARGS, "--instance-id", "sim-7"]) == 0
    out, err = capsys.readouterr()
    assert out == ""
    assert "steps=40 emitted=30 dropped=0 delivered=30" in err
    assert seen["instance_id"] == "sim-7"
    assert seen["duration_s"] == 2.0
    assert seen["real_time_factor"] == 0.0
    assert seen["config"].credentials.password == PASSWORD
    assert seen["boot_epoch"] is None  # kafka mode then reads the wall clock once, at boot


def test_boot_epoch_option_reaches_kafka_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIM_API_PASSWORD", PASSWORD)
    seen: dict[str, Any] = {}

    async def fake_run(scenario: Any, config: Any, **kwargs: Any) -> KafkaRunReport:
        seen.update(kwargs)
        return KafkaRunReport(
            stats=RunStats(steps=0, emitted=0, dropped=0), registered=[], delivered=0
        )

    monkeypatch.setattr(cli, "run_kafka_mode", fake_run)
    assert main([*KAFKA_ARGS, "--boot-epoch", "1796981400000"]) == 0
    assert seen["boot_epoch"] == 1_796_981_400_000


def test_boot_epoch_option_stamps_stdout_events(capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        main([str(SCENARIO), "--duration-s", "1", "--real-time-factor", "0", "--boot-epoch", "9"])
        == 0
    )
    lines = capsys.readouterr().out.splitlines()
    assert lines
    assert {json.loads(line)["payload"]["boot_epoch"] for line in lines} == {9}


@pytest.mark.parametrize("value", ["-1", "9007199254740992", "abc", "1.5"])
def test_boot_epoch_option_refuses_values_outside_the_contract(
    value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main([str(SCENARIO), "--boot-epoch", value])
    assert exit_info.value.code == 2
    assert "--boot-epoch" in capsys.readouterr().err

r"""Command line: run a scenario and print its events as JSON lines, or publish them to Kafka.

    uv run robofleet-sim robotics/python-simulator/scenarios/warehouse-1.yaml --duration-s 10
    uv run --env-file .env robofleet-sim robotics/python-simulator/scenarios/warehouse-1.yaml \
        --sink kafka

--sink stdout (default): events go to stdout, the summary to stderr.
--sink kafka: the simulator logs in with its service account (SIM_API_EMAIL, SIM_API_PASSWORD,
SIM_API_BASE_URL), registers the scenario robots with the backend, then publishes to
robot.telemetry.v1 on KAFKA_BOOTSTRAP_SERVERS. Logs are JSON lines on stderr. On failure it exits
non-zero with one `robofleet-sim: error: ...` line on stderr.
--boot-epoch N: payload.boot_epoch of every event (ADR-0018). Kafka mode defaults to its start
time in Unix ms; stdout mode leaves the field out unless it is given (reproducible output).

Exit codes: 0 success, 1 registration or Kafka failure, 2 usage or configuration error.
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path

from . import __version__
from .config import ConfigError, KafkaModeConfig
from .engine import Simulation
from .events import MAX_BOOT_EPOCH
from .kafka_mode import run_kafka_mode
from .kafka_sink import KafkaSinkError
from .logs import configure_logging
from .registration import RegistrationError
from .scenario import load_scenario
from .sinks import JsonLinesSink

_PROG = "robofleet-sim"


def _boot_epoch(text: str) -> int:
    """argparse type: an integer from 0 to 2^53 - 1 (the contract's range)."""
    try:
        value = int(text, 10)
    except ValueError:
        raise argparse.ArgumentTypeError("must be an integer") from None
    if not 0 <= value <= MAX_BOOT_EPOCH:
        raise argparse.ArgumentTypeError("must be from 0 to 2^53 - 1")
    return value


def _error(message: object) -> None:
    print(f"{_PROG}: error: {message}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=_PROG, description=__doc__.splitlines()[0])
    parser.add_argument("scenario", type=Path, help="scenario YAML file")
    parser.add_argument("--duration-s", type=float, default=60.0, help="simulated seconds")
    parser.add_argument(
        "--real-time-factor",
        type=float,
        default=None,
        help="override the scenario pacing (0 = as fast as possible)",
    )
    parser.add_argument("--instance-id", default="sim-1", help="producer.instance_id")
    parser.add_argument(
        "--sink",
        choices=("stdout", "kafka"),
        default="stdout",
        help="stdout: JSON lines (default); kafka: register the robots, then publish",
    )
    parser.add_argument(
        "--boot-epoch",
        type=_boot_epoch,
        default=None,
        help="payload.boot_epoch (default: Unix ms at start with --sink kafka, none otherwise)",
    )
    args = parser.parse_args(argv)
    configure_logging()

    config: KafkaModeConfig | None = None
    if args.sink == "kafka":
        try:
            config = KafkaModeConfig.from_env(os.environ)
        except ConfigError as error:
            _error(error)
            return 2

    scenario = load_scenario(args.scenario)
    if config is None:
        simulation = Simulation(
            scenario,
            JsonLinesSink(sys.stdout),
            producer_instance=args.instance_id,
            producer_version=__version__,
            real_time_factor=args.real_time_factor,
            boot_epoch=args.boot_epoch,
        )
        stats = asyncio.run(simulation.run(args.duration_s))
        print(
            f"steps={stats.steps} emitted={stats.emitted} dropped={stats.dropped}",
            file=sys.stderr,
        )
        return 0

    try:
        report = asyncio.run(
            run_kafka_mode(
                scenario,
                config,
                duration_s=args.duration_s,
                real_time_factor=args.real_time_factor,
                instance_id=args.instance_id,
                boot_epoch=args.boot_epoch,
            )
        )
    except (RegistrationError, KafkaSinkError) as error:
        _error(error)
        return 1
    stats = report.stats
    print(
        f"steps={stats.steps} emitted={stats.emitted} dropped={stats.dropped} "
        f"delivered={report.delivered}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

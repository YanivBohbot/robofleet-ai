"""Command line: run a scenario and print the events as JSON lines.

    uv run robofleet-sim robotics/python-simulator/scenarios/warehouse-1.yaml --duration-s 10

Publishing to Kafka arrives with the KafkaSink (P1-09).
"""

import argparse
import asyncio
import sys
from pathlib import Path

from . import __version__
from .engine import Simulation
from .scenario import load_scenario
from .sinks import JsonLinesSink


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="robofleet-sim", description=__doc__.splitlines()[0])
    parser.add_argument("scenario", type=Path, help="scenario YAML file")
    parser.add_argument("--duration-s", type=float, default=60.0, help="simulated seconds")
    parser.add_argument(
        "--real-time-factor",
        type=float,
        default=None,
        help="override the scenario pacing (0 = as fast as possible)",
    )
    parser.add_argument("--instance-id", default="sim-1", help="producer.instance_id")
    args = parser.parse_args(argv)

    scenario = load_scenario(args.scenario)
    simulation = Simulation(
        scenario,
        JsonLinesSink(sys.stdout),
        producer_instance=args.instance_id,
        producer_version=__version__,
        real_time_factor=args.real_time_factor,
    )
    stats = asyncio.run(simulation.run(args.duration_s))
    print(
        f"steps={stats.steps} emitted={stats.emitted} dropped={stats.dropped}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

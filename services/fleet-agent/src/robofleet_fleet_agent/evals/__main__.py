"""`python -m robofleet_fleet_agent.evals`: command-line entry of the eval runner.

Role in the architecture: parses the options and hands over to `runner.run`. Defaults target
the local dev stack (backend on 3000, agent on 8100); pass --assistant-url to point elsewhere.
"""

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .runner import run

DEFAULT_DATASET = Path("services/fleet-agent/evals/fleet_eval.jsonl")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m robofleet_fleet_agent.evals")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--assistant-url", default="http://127.0.0.1:8100")
    parser.add_argument(
        "--backend-url",
        default=os.environ.get("FLEET_AGENT_BACKEND_URL") or "http://127.0.0.1:3000",
    )
    parser.add_argument("--email", default="observer@robofleet.local")
    parser.add_argument(
        "--password-env",
        default="SEED_OBSERVER_PASSWORD",
        help="name of the environment variable that holds the password (never printed)",
    )
    parser.add_argument(
        "--agent-log",
        type=Path,
        default=None,
        help="the agent's JSON log file, to report token usage per case",
    )
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())

"""`python -m robofleet_fleet_agent.evals`: command-line entry of the eval runner.

Run it from the repository root; the defaults target the local dev stack.
"""

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .runner import run

EVALS = Path("services/fleet-agent/evals")
DEFAULT_DATASET = EVALS / "fleet_eval.jsonl"
DEFAULT_RESULT = EVALS / "result.json"
# Not the agent's default directory: the eval erases conversations there.
DEFAULT_MEMORY_DIR = Path(".fleet-agent-memory/eval")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m robofleet_fleet_agent.evals")
    parser.add_argument(
        "--agent-log", type=Path, required=True, help="the running agent's JSON log file"
    )
    parser.add_argument("--repeat", type=int, default=1, help="how many times to ask each case")
    parser.add_argument(
        "--cases", help="ask only these case ids (i01,p04) and write no result file"
    )
    parser.add_argument("--assistant-url", default="http://127.0.0.1:8100")
    parser.add_argument(
        "--backend-url",
        default=os.environ.get("FLEET_AGENT_BACKEND_URL") or "http://127.0.0.1:3000",
    )
    parser.add_argument(
        "--memory-dir",
        type=Path,
        default=DEFAULT_MEMORY_DIR,
        help="the FLEET_AGENT_MEMORY_DIR of the running agent. The conversations of the test "
        "accounts are ERASED there",
    )
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--result", type=Path, default=DEFAULT_RESULT)
    args = parser.parse_args(argv)
    if args.repeat < 1:
        parser.error("--repeat must be at least 1")
    return run(args)


if __name__ == "__main__":
    sys.exit(main())

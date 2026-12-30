"""`python -m robofleet_fleet_agent.evals`: runs the live eval, or checks its result (`--check`).

Run it from the repository root; the defaults target the local dev stack.
"""

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .check_result import check
from .run_evaluation import run

EVALS = Path("apps/ai-agent/evals")
DEFAULT_DATASET = EVALS / "fleet_eval.jsonl"
DEFAULT_RESULT = EVALS / "result.json"
# Not the agent's default directory: the eval erases conversations there.
DEFAULT_MEMORY_DIR = Path(".fleet-agent-memory/eval")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m robofleet_fleet_agent.evals")
    parser.add_argument(
        "--check",
        action="store_true",
        help="ask nothing: check that the committed result is up to date and good enough (free)",
    )
    parser.add_argument("--agent-log", type=Path, help="the running agent's JSON log file")
    parser.add_argument("--repeat", type=int, default=1, help="how many times to ask each case")
    parser.add_argument(
        "--cases", help="ask only these case ids (i01,p04) and write no result file"
    )
    # No default: 8100 is the dashboard's agent, and the eval erases conversations.
    parser.add_argument("--assistant-url", help="the running agent, such as http://127.0.0.1:8101")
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
    if args.check:
        return check(args.result, args.dataset)
    if args.agent_log is None or args.assistant_url is None:
        parser.error("a live run needs --agent-log and --assistant-url")
    if args.repeat < 1:
        parser.error("--repeat must be at least 1")
    return run(args)


if __name__ == "__main__":
    sys.exit(main())

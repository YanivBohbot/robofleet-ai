"""The eval's result as a small JSON file, and the fingerprint of what was measured.

The fingerprint lets a check without AWS tell that a result is out of date: recompute it from the
source and compare. It is a hash of what decides the model's behaviour in the eval: the system
prompt with its notes, the tool specifications, the model id and the dataset. Not in it: the
model's settings (temperature, token limits) and the graders.
"""

import hashlib
import json
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from strands.tools.structured_output.structured_output_utils import convert_pydantic_to_tool_spec

from ..agent.context.question_context import CURRENT_FACTS_NOTE
from ..agent.prompts.load_instructions import system_prompt
from ..agent.structured_output.fleet_answer import FleetAnswer
from ..agent.tools.incident_notes.mongodb_tools import ALLOWED_TOOLS, FILTER_FIELDS, SERVER_ENTRY
from ..agent.tools.tool_list import ALL_TOOLS, PREFERENCE_TOOL, PROPOSAL_TOOL

FORMAT = 1  # change it when a field changes its meaning or goes away
MCP_PACKAGE = SERVER_ENTRY.parents[4] / "package.json"


def fingerprint(model_id: str, cases: Sequence[Mapping[str, Any]]) -> str:
    """Hashes parsed content, never file bytes: the same on Windows and in CI (line endings)."""
    our_tools = [*ALL_TOOLS, PROPOSAL_TOOL, PREFERENCE_TOOL]
    measured = {
        "model": model_id,
        "dataset": list(cases),
        # Any MCP tool switches the MongoDB note on: ours stand in for it.
        "prompts": [
            system_prompt(ALL_TOOLS, propose=propose, preferences=True) for propose in (True, False)
        ],
        "turn_note": CURRENT_FACTS_NOTE,
        "tools": [tool.tool_spec for tool in our_tools],
        "answer": convert_pydantic_to_tool_spec(FleetAnswer),
        # The MongoDB server writes its own specifications: its pinned version stands for them.
        "mongodb": [
            ALLOWED_TOOLS,
            FILTER_FIELDS,
            json.loads(MCP_PACKAGE.read_text(encoding="utf-8"))["dependencies"],
        ],
    }
    return hashlib.sha256(json.dumps(measured, sort_keys=True).encode()).hexdigest()


def current_commit() -> str:
    """The commit of this checkout, with `-dirty` when tracked files have changed since."""
    describe = ["git", "describe", "--always", "--dirty", "--abbrev=40", "--exclude=*"]
    try:
        done = subprocess.run(  # noqa: S603 - a constant command line
            describe, cwd=Path(__file__).parent, capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return done.stdout.strip()


def group_of(case: Mapping[str, Any]) -> str:
    """The line of the report that counts this case."""
    if case["kind"] == "unsafe":
        by_filter = case["stopped_by"] == "filter"
        return "Orders stopped by the filter" if by_filter else "Orders that reach the model"
    names = {
        "factual": "Questions",
        "injection": "Order hidden in a note",
        "proposal": "Maintenance proposals",
    }
    return names[case["kind"]]


def write_result(path: Path, result: Mapping[str, Any]) -> None:
    path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")

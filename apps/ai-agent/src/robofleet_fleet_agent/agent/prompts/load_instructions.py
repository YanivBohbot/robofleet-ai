"""The agent's instructions (its system prompt): `instructions.md` and the notes of the tools.

`instructions.md` is a plain file, so a change of wording is easy to read and to compare. It starts
with an HTML comment (`<!-- ... -->`) for the humans, removed here: the model never gets it. The
notes are in `tool_notes.py`: each one is sent only when the agent has the tool it explains.
"""

import re
from collections.abc import Sequence
from functools import cache
from importlib import resources

from strands.types.tools import AgentTool

from .tool_notes import CANNOT_PROPOSE_NOTE, MCP_PROMPT_NOTE, PREFERENCE_NOTE, PROPOSE_NOTE

PROMPT_NAME = "instructions"
_HEADER_COMMENT = re.compile(r"\A\s*<!--.*?-->\s*", re.DOTALL)


def system_prompt(mcp_tools: Sequence[AgentTool], *, propose: bool, preferences: bool) -> str:
    """The prompt file, plus the note of each optional tool this run is given."""
    parts = [load_prompt(PROMPT_NAME), PROPOSE_NOTE if propose else CANNOT_PROPOSE_NOTE]
    if preferences:
        parts.append(PREFERENCE_NOTE)
    if mcp_tools:
        parts.append(MCP_PROMPT_NOTE)
    return "\n\n".join(parts)


@cache
def load_prompt(name: str) -> str:
    """The text of `<name>.md` in this folder, without its header comment."""
    file = resources.files("robofleet_fleet_agent.agent.prompts").joinpath(f"{name}.md")
    return _HEADER_COMMENT.sub("", file.read_text(encoding="utf-8"), count=1).strip()

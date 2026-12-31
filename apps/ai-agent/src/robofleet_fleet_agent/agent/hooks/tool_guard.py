"""Hook: refuse a tool call that is not on the list of allowed names, or one too many.

The agent only gets the tools of `agent/tools/tool_list.py`, but this guard does not trust that: the
model can invent a name. It also counts the calls of one question (`FleetRequest.max_tool_calls`).

Strands concept: hooks. `register_hooks` links our function to an event; setting
`BeforeToolCallEvent.cancel_tool = "message"` makes Strands skip the tool and give the model that
message as an error.

- `FleetAnswer` also runs as a tool: always allowed, never counted.
- Any call is refused when its arguments hold text without a UTF-8 form (a lone surrogate), or are
  nested too deep: they could be neither saved in the memory nor sent to an MCP server.
"""

import json
from typing import Any

from strands.hooks import BeforeToolCallEvent, HookProvider, HookRegistry

from ..fleet_request import fleet_request_from
from ..middleware.failed_tool_calls import INVALID_ARGUMENTS

NOT_ALLOWED = "This tool is not allowed. Use only the listed read-only fleet tools."
BUDGET_SPENT = "Tool call budget spent for this question: answer with the data you already have."
MAX_ARGUMENT_DEPTH = 20  # the deepest real call, a MongoDB filter, needs about five


class ToolGuard(HookProvider):
    def __init__(self, allowed: frozenset[str], answer_tool_name: str) -> None:
        self._allowed = allowed
        self._answer_tool_name = answer_tool_name

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeToolCallEvent, self.check_tool_call)

    def check_tool_call(self, event: BeforeToolCallEvent) -> None:
        name = event.tool_use["name"]
        if not _can_be_saved(event.tool_use["input"]):
            # `tool_use` is the very object in `agent.messages` (strands 1.70.0): emptied here, the
            # history can be saved, and the user's next question works.
            event.tool_use["input"] = {}
            event.cancel_tool = INVALID_ARGUMENTS
            return
        if name == self._answer_tool_name:
            return
        if name not in self._allowed:
            event.cancel_tool = NOT_ALLOWED
            return
        request = fleet_request_from(event.invocation_state)
        if not request.take_budget():
            event.cancel_tool = BUDGET_SPENT


def _can_be_saved(arguments: Any) -> bool:
    """False when they are nested too deep, or hold a string (keys included) without UTF-8 form."""
    if _is_too_deep(arguments):
        return False
    try:
        json.dumps(arguments, ensure_ascii=False).encode()
    except (UnicodeEncodeError, RecursionError):
        return False
    return True


def _is_too_deep(arguments: Any) -> bool:
    """Goes down one level at a time, without recursion: any depth is safe to measure."""
    level = [arguments]
    for _ in range(MAX_ARGUMENT_DEPTH):
        level = [
            inner
            for outer in level
            if isinstance(outer, dict | list)
            for inner in (outer.values() if isinstance(outer, dict) else outer)
        ]
    return any(isinstance(value, dict | list) for value in level)

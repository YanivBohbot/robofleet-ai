"""Hook: cancel any tool call that is not on the allow-list, and cap tool calls per question.

A defence-in-depth check BEFORE every tool call, outside the model's control. The agent is only
given the tools of `tools/registry.py`, but this guard does not trust that: a name that is
not allowed (a hallucinated tool, a tool added by mistake) is cancelled, and the per-request
budget (`FleetRequest.max_tool_calls`) is enforced.

Strands concept: hooks. `HookProvider.register_hooks(registry)` subscribes callbacks to typed
events; setting `BeforeToolCallEvent.cancel_tool = "message"` makes Strands skip the tool and give
the model an error result with that message (strands 1.70.0, `strands/hooks/events.py`,
`strands/hooks/registry.py`).

- The structured-answer tool (`FleetAnswer`) also runs as a tool: always allowed, never counted.
- Any call, the answer included, is refused when its arguments hold text without a UTF-8 form (a
  lone surrogate). It could be neither saved in the memory nor sent to an MCP server.
"""

import json
from typing import Any

from strands.hooks import BeforeToolCallEvent, HookProvider, HookRegistry

from ..context.request_context import fleet_request_from
from ..middleware.backend_errors import INVALID_ARGUMENTS

NOT_ALLOWED = "This tool is not allowed. Use only the listed read-only fleet tools."
BUDGET_SPENT = "Tool call budget spent for this question: answer with the data you already have."


class ToolGuard(HookProvider):
    def __init__(self, allowed: frozenset[str], answer_tool_name: str) -> None:
        self._allowed = allowed
        self._answer_tool_name = answer_tool_name

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeToolCallEvent, self.check_tool_call)

    def check_tool_call(self, event: BeforeToolCallEvent) -> None:
        name = event.tool_use["name"]
        if not _has_utf8_form(event.tool_use["input"]):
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


def _has_utf8_form(arguments: Any) -> bool:
    """False when a string, at any depth, keys included, cannot be encoded."""
    try:
        json.dumps(arguments, ensure_ascii=False).encode()
    except UnicodeEncodeError:
        return False
    return True

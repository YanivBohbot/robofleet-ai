"""Hook: cancel any tool call that is not on the allow-list, and cap tool calls per question.

Role in the architecture: a defense-in-depth check that runs BEFORE every tool call, outside the
model's control. The agent is only given read-only tools (`tools/registry.py`), but this guard
does not trust that: a name that is not allowed (a hallucinated tool, a tool added by mistake)
is cancelled. It also enforces the per-request tool budget (`FleetRequest.max_tool_calls`).

Strands concepts shown here (verified in strands 1.69.0, `strands/hooks/events.py` and
`strands/hooks/registry.py`):
- `HookProvider.register_hooks(registry)` subscribes callbacks to typed events;
- `BeforeToolCallEvent.cancel_tool = "message"` cancels the call: Strands does not run the tool
  and gives the model an error result with this message instead.
The structured-answer tool (`FleetAnswer`, see `agents/answer.py`) also goes through tool
execution, so it is always allowed and never counted against the budget.
"""

from typing import Any

from strands.hooks import BeforeToolCallEvent, HookProvider, HookRegistry

from ..context.request_context import fleet_request_from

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
        if name == self._answer_tool_name:
            return
        if name not in self._allowed:
            event.cancel_tool = NOT_ALLOWED
            return
        request = fleet_request_from(event.invocation_state)
        if not request.take_budget():
            event.cancel_tool = BUDGET_SPENT

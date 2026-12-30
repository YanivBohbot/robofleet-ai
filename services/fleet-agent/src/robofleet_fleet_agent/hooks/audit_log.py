"""Hook: one structured JSON log line per tool call (name, duration, outcome), no payloads.

The audit trail of a request: each line carries the `correlation_id`, so it joins the API's
request line and the backend's logs. It also records the tools that succeeded, which the API
returns as `tools_used`. Never logged: tool arguments, results, the token.

Strands concept: a `HookProvider` callback on `AfterToolCallEvent`, which fires after every tool
call with `duration`, `result` (with its `status`), `exception` and `cancel_message` (strands
1.70.0, `strands/hooks/events.py`).

- A name not on the allow-list was chosen by the model (maybe injected text): logged as
  `not_allowed`, never returned in `tools_used`.
- A data error returned by a tool (`status: "error"`) is audited as `error`, with no class.
"""

from typing import Any

from strands.hooks import AfterToolCallEvent, HookProvider, HookRegistry

from ..config.json_logs import get_logger
from ..context.request_context import fleet_request_from

_log = get_logger("audit")


def tool_outcome(event: AfterToolCallEvent) -> str:
    if event.cancel_message is not None:
        return "cancelled"
    if event.exception is not None or event.result.get("status") == "error":
        return "error"
    return "ok"


class AuditLog(HookProvider):
    def __init__(self, allowed: frozenset[str], answer_tool_name: str) -> None:
        self._allowed = allowed
        self._answer_tool_name = answer_tool_name

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(AfterToolCallEvent, self.log_tool_call)

    def log_tool_call(self, event: AfterToolCallEvent) -> None:
        request = fleet_request_from(event.invocation_state)
        name = event.tool_use["name"]
        outcome = tool_outcome(event)
        if name in self._allowed:
            # The dashboard shows this list as "Data used": a failed call gave no data.
            if outcome == "ok" and name not in request.tools_used:
                request.tools_used.append(name)
        elif name != self._answer_tool_name:
            name = "not_allowed"
        _log.info(
            "tool call",
            extra={
                "fields": {
                    # Taken from the request itself: Strands may run tools in other asyncio tasks.
                    "correlation_id": request.correlation_id,
                    "tool": name,
                    "outcome": outcome,
                    "duration_ms": None
                    if event.duration is None
                    else round(event.duration * 1000, 1),
                    "error_class": None
                    if event.exception is None
                    else type(event.exception).__name__,
                }
            },
        )

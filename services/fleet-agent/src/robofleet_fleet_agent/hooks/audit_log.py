"""Hook: one structured JSON log line per tool call (name, duration, outcome), no payloads.

Role in the architecture: the audit trail of what the agent did for a request. Each line carries
the request's `correlation_id` (set by the API in `config/json_logs.py`), so it can be joined
with the API's request line and the backend's logs. It also records the tool names on the
per-request context, which the API returns as `tools_used`.

Never logged: tool arguments, tool results, the token. Only the tool name, the duration, the
outcome (`ok`, `error`, `cancelled`) and an exception class name. A name that is not on the
allow-list is chosen by the model (it could be injected text), so it is logged as `not_allowed`
and never returned in `tools_used`.

`error` covers an exception and a data error alike: our tools return a data error (robot not
found, invalid argument, store unavailable) as a result with `status: "error"`
(`context/tool_data.py` `render_tool_error`), so it is audited as `error` with no `error_class`.

Strands concept shown here: `AfterToolCallEvent` fires after every tool call, successful or not,
with `duration` (seconds), `result` (the ToolResult, with `status`), `exception` and
`cancel_message` (strands 1.69.0, `strands/hooks/events.py`).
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
        if name in self._allowed:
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
                    "outcome": tool_outcome(event),
                    "duration_ms": None
                    if event.duration is None
                    else round(event.duration * 1000, 1),
                    "error_class": None
                    if event.exception is None
                    else type(event.exception).__name__,
                }
            },
        )

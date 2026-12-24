"""Hook: wrap every MCP tool result as untrusted, size-capped tool data (ADR-0019).

Our own tools wrap their output (`context/tool_data.py`), but an MCP result comes straight from
a third-party server. This hook replaces it with the same `<tool_data>` block: the server's
structured result when it has one (else its text), `<` `>` escaped, the usual caps.

Strands concept: `AfterToolCallEvent.result` is writable; the value set here is what the model
receives (strands 1.70.0, `strands/hooks/events.py`, `AfterToolCallEvent._can_write`).

- mongodb-mcp-server 3.5.0 sends a text copy (with its own untrusted-data markers) and a
  `structuredContent` copy: keeping only the second halves the tokens and leaves ONE marker kind.
- A call cancelled by `hooks/tool_guard.py` keeps its refusal message untouched.
"""

from typing import Any

from strands.hooks import AfterToolCallEvent, HookProvider, HookRegistry

from ..context.tool_data import render_tool_data

MAX_TEXT_CHARS = 2_000  # errors and text-only results; render_tool_data caps the rest


class McpResultWrapper(HookProvider):
    """Wraps the results of the MCP tools listed at startup; other tools are left alone."""

    def __init__(self, mcp_tool_names: frozenset[str]) -> None:
        self._names = mcp_tool_names

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(AfterToolCallEvent, self.wrap_result)

    def wrap_result(self, event: AfterToolCallEvent) -> None:
        name = event.tool_use["name"]
        if name not in self._names or event.cancel_message is not None:
            return
        text = " ".join(str(block.get("text", "")) for block in event.result["content"])
        # An MCPToolResult may also carry structuredContent and metadata (dropped below).
        structured = dict(event.result).get("structuredContent")
        if event.result["status"] != "success":
            data: dict[str, Any] = {"error": text[:MAX_TEXT_CHARS]}
        elif isinstance(structured, dict):
            data = structured
        else:
            data = {"text": text[:MAX_TEXT_CHARS]}
        # A list of documents is capped item by item (see `context/tool_data.py`).
        list_key = "documents" if isinstance(data.get("documents"), list) else None
        rendered = render_tool_data(f"mcp:{name}", data, list_key=list_key)
        event.result = {
            "toolUseId": event.result["toolUseId"],
            "status": event.result["status"],
            "content": [{"text": rendered}],
        }

"""Hook: mark every MCP tool result as data, like our own tools do (`agent/tools/mark_as_data.py`).

Strands concept: `AfterToolCallEvent.result` can be replaced; what is set here is what the model
receives.

The server sends each result twice, as text and as `structuredContent`: keeping only the second
halves the tokens.
"""

from typing import Any

from strands.hooks import AfterToolCallEvent, HookProvider, HookRegistry

from ..tools.mark_as_data import render_tool_data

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
        # A list of documents is capped item by item (see `agent/tools/mark_as_data.py`).
        list_key = "documents" if isinstance(data.get("documents"), list) else None
        rendered = render_tool_data(f"mcp:{name}", data, list_key=list_key)
        event.result = {
            "toolUseId": event.result["toolUseId"],
            "status": event.result["status"],
            "content": [{"text": rendered}],
        }

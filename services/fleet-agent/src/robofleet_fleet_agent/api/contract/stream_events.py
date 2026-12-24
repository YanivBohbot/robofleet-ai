"""The public events of `POST /assistant/v1/chat/stream`: an allow-list, never a raw event.

Some Strands events carry the model's text, tool inputs and results, or the invocation state
(which holds the caller's token), so nothing is forwarded as is. `ToolProgress` reads two fields
of two event kinds and builds a new `{id, name, status}` event; only `tool`, `final` and the
`: ping` comment reach the browser. Wire examples and rules: `ARCHITECTURE.md`, section 4.3.

Strands concept: stream event shapes. The model's `message` event (role `assistant`, `toolUse`
blocks) is yielded BEFORE its tools run, the tool results (role `user`, `toolResult` with a
`status`) after the batch (strands 1.70.0, `strands/event_loop/event_loop.py`).

- Only allow-listed tool names are shown (never `FleetAnswer` or an invented name); the id is
  our own counter, not Strands' `toolUseId`.
"""

import json
from collections.abc import Mapping
from typing import Any, Literal, TypedDict

from fastapi import Response

PING = b": ping\n\n"
ToolStatus = Literal["started", "succeeded", "failed"]


class ToolEvent(TypedDict):
    id: str  # per-run counter, not the model's toolUseId
    name: str  # an allow-listed tool name
    status: ToolStatus


class ToolProgress:
    """Reads Strands stream events and returns the public `tool` events they imply."""

    def __init__(self, allowed: frozenset[str]) -> None:
        self._allowed = allowed
        self._ids: dict[str, str] = {}  # toolUseId -> public id
        self._names: dict[str, str] = {}  # toolUseId -> tool name
        self._ended: set[str] = set()

    def read(self, event: Mapping[str, Any]) -> list[ToolEvent]:
        message = event.get("message")
        if not isinstance(message, Mapping):
            return []
        events: list[ToolEvent] = []
        for block in message.get("content") or []:
            if message.get("role") == "assistant" and "toolUse" in block:
                started = self._started(block["toolUse"])
                events.extend([started] if started else [])
            elif message.get("role") == "user" and "toolResult" in block:
                ended = self._ended_event(block["toolResult"])
                events.extend([ended] if ended else [])
        return events

    def _started(self, tool_use: Mapping[str, Any]) -> ToolEvent | None:
        name, use_id = tool_use.get("name"), tool_use.get("toolUseId")
        if name not in self._allowed or not isinstance(use_id, str) or use_id in self._ids:
            return None
        self._ids[use_id] = f"tool-{len(self._ids) + 1}"
        self._names[use_id] = str(name)
        return ToolEvent(id=self._ids[use_id], name=str(name), status="started")

    def _ended_event(self, tool_result: Mapping[str, Any]) -> ToolEvent | None:
        use_id = tool_result.get("toolUseId")
        if not isinstance(use_id, str) or use_id not in self._ids or use_id in self._ended:
            return None
        self._ended.add(use_id)
        # Our tools return a data error (robot not found, store down) as `status: "error"`.
        status: ToolStatus = "failed" if tool_result.get("status") == "error" else "succeeded"
        return ToolEvent(id=self._ids[use_id], name=self._names[use_id], status=status)


def sse(event: str, data: Mapping[str, Any]) -> bytes:
    """One SSE event. `json.dumps` escapes newlines, so `data` is always a single line."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


def final_data(response: Response) -> dict[str, Any]:
    """The `final` event's data: the JSON route's 200 body, or its problem details, nested."""
    body: dict[str, Any] = json.loads(bytes(response.body))
    if response.status_code == 200:
        return body
    return {"status": "error", "problem": body}

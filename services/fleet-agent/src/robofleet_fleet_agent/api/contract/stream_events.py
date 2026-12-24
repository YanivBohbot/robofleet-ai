"""The public events of `POST /assistant/v1/chat/stream`: an allow-list, never a raw event.

Role in the architecture: the wire format of the streaming route (`pipeline/chat_stream.py`).
Strands yields many events while an agent runs (`Agent.stream_async`); some carry the model's
text, the tool inputs, the tool results, or the invocation state (which holds the caller's
token: strands 1.70.0 `strands/types/_events.py`, `ModelStreamEvent.prepare` merges it into the
delta events). So nothing is forwarded as is: `ToolProgress` reads two fields of two event kinds
and builds a new, small event. Only two event types and one comment ever reach the browser:

    event: tool
    data: {"id": "tool-1", "name": "get_fleet_live_state", "status": "started"}

    event: tool
    data: {"id": "tool-1", "name": "get_fleet_live_state", "status": "succeeded"}

    : ping

    event: final
    data: {"answer": "...", "refused": false, "tools_used": [...], "correlation_id": "..."}

Strands concept shown here: the stream event shapes. A tool call is seen in the `message`
events (checked in strands 1.70.0 `strands/event_loop/event_loop.py`): the model's message
(`ModelMessageEvent`, role `assistant`, with `toolUse` blocks) is yielded BEFORE its tools run,
and the tool results (`ToolResultMessageEvent`, role `user`, `toolResult` blocks with a
`status`) once the batch is done. `current_tool_use` is not used: it repeats for every input
delta, and `ToolResultEvent` is not a callback event, so `stream_async` never yields it. The
docs' browser guide (strandsagents.com, "Streaming to the browser", TypeScript) uses the same
three statuses, a tool name and a call id, and never the input or the result.

Rules:
- only a tool on the allow-list is shown (ours, the MCP tools listed at startup, the proposal
  tool): never `FleetAnswer` (the structured answer) and never a name the model made up;
- the id is a per-run counter (`tool-1`, `tool-2`...), not Strands' `toolUseId`;
- a tool that `started` may have no end event when the run stopped first (a proposal interrupt,
  a limit, a cancellation): the `final` event closes them all;
- `final`: on success, exactly the JSON route's 200 body; on an error after the stream started,
  `{"status": "error", "problem": <the JSON route's problem details body>}` (nested, since the
  problem has its own integer `status`).

Contents:
- `PING`: the keep-alive comment (sent every 15 s by `pipeline/chat_stream.py`).
- `ToolEvent`: the data of a `tool` event.
- `ToolProgress`: Strands events in, `ToolEvent`s out (the allow-list mapper).
- `sse`: one SSE event as bytes.
- `final_data`: the data of the `final` event, from the response the JSON route would send.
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

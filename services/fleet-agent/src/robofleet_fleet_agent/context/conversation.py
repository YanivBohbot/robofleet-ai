"""The conversation the model sees: the dashboard's short history, cleaned for Bedrock.

With the server-side memory off, the dashboard sends the last turns with each question; this file
turns them into Strands messages, shaped the way the Bedrock Converse API accepts (start with a
user turn, alternate roles, no blank text) and distrusted: `<` `>` escaped in every item, every
assistant item wrapped in `<unverified_history>`. The exact rules: ARCHITECTURE.md 4.7.

Strands concept: a context manager decides what stays in the context window. Before each model
call it runs its strategies; `Offload.drop("*").when(preserve_recent=N)` removes the messages
older than the N most recent and leaves one short `[Dropped: ...]` text (strands 1.70.0,
`strands/context_manager/`, `strands/_context_manager/strategies/offload/`).

- Always kept: the first message, the current question, a tool call together with its result.
- If the model still says "too long", Strands calls again at most 3 times, with fewer messages.
- `archive=False`: the removed messages are not stored, and the model gets no extra tool.
"""

from collections.abc import Sequence
from typing import Literal

from strands.context_manager import ContextManager, Offload
from strands.types.content import Message, Messages

HistoryRole = Literal["user", "assistant"]
RECENT_MESSAGES = 40  # 10 history items + up to 8 turns of model and tool messages fit easily
# With the server-side memory (ADR-0019) this bounds what a user's next question re-sends: about
# the last 3 questions with their tool calls and results.
MEMORY_RECENT_MESSAGES = 20
UNVERIFIED_OPEN = "<unverified_history>"
UNVERIFIED_CLOSE = "</unverified_history>"


def escape_angle_brackets(text: str) -> str:
    return text.replace("<", "&lt;").replace(">", "&gt;")


def _history_text(role: HistoryRole, content: str) -> str:
    text = escape_angle_brackets(content)
    if role == "assistant":
        return f"{UNVERIFIED_OPEN}{text}{UNVERIFIED_CLOSE}"
    return text


def history_to_messages(history: Sequence[tuple[HistoryRole, str]]) -> Messages:
    messages: Messages = []
    for role, content in history:
        if not content.strip():
            continue
        text = _history_text(role, content.strip())
        if not messages and role == "assistant":
            continue
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].append({"text": text})
            continue
        messages.append(Message(role=role, content=[{"text": text}]))
    while messages and messages[-1]["role"] == "user":
        messages.pop()
    return messages


def build_context_manager(recent_messages: int = RECENT_MESSAGES) -> ContextManager:
    """A new one for each agent: a strategy keeps the state of its agent."""
    return ContextManager(
        strategies=[Offload.drop("*").when(preserve_recent=recent_messages)], archive=False
    )

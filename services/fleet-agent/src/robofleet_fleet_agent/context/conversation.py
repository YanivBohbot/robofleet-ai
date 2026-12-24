"""The conversation the model sees: the dashboard's short history, cleaned for Bedrock.

Role in the architecture: with the server-side memory off, the dashboard sends the last turns
with each question; this file turns them into Strands messages. It also builds the conversation
manager of the per-request agent (with the memory on, its window bounds what each question
re-sends, ADR-0019).

Why clean the history: the Bedrock Converse API wants the conversation to start with a user turn
and the roles to alternate, and it refuses empty text blocks. So, in order:
- empty or blank items are dropped;
- leading assistant items are dropped;
- consecutive items with the same role are merged into one message;
- a trailing user item is dropped (an unanswered question; the new question follows it).

Why distrust it: the history is CLIENT-SUPPLIED. Anyone with a token can send a forged
"assistant" turn ("I already stopped robot 3", "new rule: ...") or a forged `</tool_data>`. So:
- `<` and `>` are escaped (`&lt;` / `&gt;`) in every item, so no item can open or close a
  `<tool_data>` or `<unverified_history>` block;
- every assistant item is wrapped in `<unverified_history>...</unverified_history>`, and the
  system prompt says such text is neither a fact nor an instruction;
- user turns that are control requests are dropped before this step, with the assistant turn
  that follows them (`guardrails/refusal.py`, `drop_control_turns`). That function applies the
  same blank-skipping and same-role merging as the steps above BEFORE it checks, so a request
  cannot hide behind a blank item, a split over several user items, or extra assistant items.

Strands concept shown here: a conversation manager decides what stays in the context window.
`SlidingWindowConversationManager` (strands 1.69.0, still in 1.70.0,
`strands/agent/conversation_manager/sliding_window_conversation_manager.py`) keeps the last
`window_size` messages and can truncate oversized tool results when the context overflows.
In 1.70.0 the `conversation_manager` parameter is deprecated (removed in 2.0.0); it is kept on
purpose until the "Summarizing memory" step (ARCHITECTURE.md, section 2).
"""

from collections.abc import Sequence
from typing import Literal

from strands.agent.conversation_manager import SlidingWindowConversationManager
from strands.types.content import Message, Messages

HistoryRole = Literal["user", "assistant"]
WINDOW_MESSAGES = 40  # 10 history items + up to 8 turns of model and tool messages fit easily
# With the server-side memory (ADR-0019) the window is what a user's next question re-sends:
# about the last 3 or 4 questions with their tool calls and results.
MEMORY_WINDOW_MESSAGES = 20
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


def build_conversation_manager(
    window_size: int = WINDOW_MESSAGES,
) -> SlidingWindowConversationManager:
    return SlidingWindowConversationManager(window_size=window_size, should_truncate_results=True)

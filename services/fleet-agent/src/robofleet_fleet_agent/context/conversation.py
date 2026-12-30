"""How much of a user's remembered conversation goes to the model (ADR-0019).

Strands concept: a context manager decides what stays in the context window. Before each model
call it runs its strategies; `Offload.drop("*").when(preserve_recent=N)` removes the messages
older than the N most recent and leaves one short `[Dropped: ...]` text (strands 1.70.0,
`strands/context_manager/`, `strands/_context_manager/strategies/offload/`).

- Always kept: the first message, the current question, a tool call together with its result.
- If the model still says "too long", Strands calls again at most 3 times, with fewer messages.
- `archive=False`: the removed messages are not stored, and the model gets no extra tool.
"""

from strands.context_manager import ContextManager, Offload

RECENT_MESSAGES = 20  # about the last 3 questions with their tool calls and results


def build_context_manager() -> ContextManager:
    """A new one for each agent: a strategy keeps the state of its agent."""
    return ContextManager(
        strategies=[Offload.drop("*").when(preserve_recent=RECENT_MESSAGES)], archive=False
    )

"""Which messages of the conversation are sent to the model again: the most recent ones.

The conversation of a user goes on from one question to the next (`agent/memory/`). Sent whole, it
would cost more each time, and end up too big for the model.

Strands concept: a context manager (`ContextManager`), given to the agent as `context_manager`. Its
strategies say what to remove before a model call.
"""

from strands.context_manager import ContextManager, Offload

RECENT_MESSAGES = 20  # about the last 3 questions with their tool calls and results


def build_context_manager() -> ContextManager:
    """How much of the conversation goes to the model: the most recent messages.

    Before each model call, older ones are removed and one short `[Dropped: ...]` text is left.
    Always kept: the first message, the current question, a tool call together with its result. If
    the model still says "too long", Strands calls again at most 3 times, with fewer messages.
    `archive=False`: the removed messages are not stored, and the model gets no extra tool.

    A new one for each agent: a strategy keeps the state of its agent."""
    return ContextManager(
        strategies=[Offload.drop("*").when(preserve_recent=RECENT_MESSAGES)], archive=False
    )

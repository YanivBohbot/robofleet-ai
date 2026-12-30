"""The conversation of each user: saved in local files, one per user (ADR-0019).

Strands concepts: a session manager (`SnapshotSessionManager`) loads the user's conversation when
the agent is built, and saves it after each run. A context manager (`ContextManager`) decides which
messages are sent to the model again.

- Strands takes no lock, and two browser tabs would be two agents on one file: `hold()` runs one
  user's requests one after the other.
- `session_id()` separates the users: it is made here, from the id the backend gave, and never
  chosen by the client.
"""

import asyncio
import hashlib
from collections import defaultdict

from strands.context_manager import ContextManager, Offload
from strands.session import SnapshotSessionManager
from strands.storage import LocalFileStorage

RECENT_MESSAGES = 20  # about the last 3 questions with their tool calls and results


class ConversationMemory:
    def __init__(self, directory: str) -> None:
        self.storage = LocalFileStorage(directory)
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    def session_manager(self, subject: str) -> SnapshotSessionManager:
        return SnapshotSessionManager(session_id(subject), storage=self.storage)

    def hold(self, subject: str) -> asyncio.Lock:
        """The lock to hold while this user's agent runs (`async with memory.hold(sub):`)."""
        return self._locks[session_id(subject)]


def session_id(subject: str) -> str:
    """The Strands session id of one user: a hash, so the raw user id is never stored.

    Only `[a-z0-9-]`: a safe Strands storage key (no path separator). Why `u2-`: the files saved
    under `u-` hold the state of the old conversation manager, and Strands refuses to load them
    with a context manager. The new prefix starts every user afresh and leaves the old files as
    they are, so going back to the previous version still works (2026-12-25)."""
    return "u2-" + hashlib.sha256(b"memory:" + subject.encode("utf-8")).hexdigest()[:32]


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

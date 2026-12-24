"""The conversation memory: one Strands snapshot session per user, in local files (ADR-0019).

How the agent remembers a user's conversation across requests: the pattern of the Strands docs
("Session Management") as it is, plus a lock per user.

Strands concept: a session manager. `SnapshotSessionManager(session_id,
storage=LocalFileStorage(directory))`, given to `Agent(session_manager=...)`, restores the user's
latest snapshot when the agent is built and saves it after each run (strands 1.70.0,
`strands/session/snapshot_session_manager.py`, `strands/storage/local_file_storage.py`).

- The docs: one live writer per conversation, no lock in the built-in managers. Two browser tabs
  would be two live agents, so `hold()` runs one user's requests one after the other.
"""

import asyncio
from collections import defaultdict

from strands.session import SnapshotSessionManager
from strands.storage import LocalFileStorage

from .session_ids import session_id


class ConversationMemory:
    def __init__(self, directory: str) -> None:
        self.storage = LocalFileStorage(directory)
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    def session_manager(self, subject: str) -> SnapshotSessionManager:
        return SnapshotSessionManager(session_id(subject), storage=self.storage)

    def hold(self, subject: str) -> asyncio.Lock:
        """The lock to hold while this user's agent runs (`async with memory.hold(sub):`)."""
        return self._locks[session_id(subject)]

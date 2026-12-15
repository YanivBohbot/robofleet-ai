"""The conversation memory: one Strands snapshot session per user, in local files.

Role in the architecture: how the agent remembers a user's conversation across requests
(ADR-0019). It is the pattern of the Strands docs ("Session Management") as it is:

    SnapshotSessionManager(session_id, storage=LocalFileStorage(directory))

(strands 1.69.0, `strands/session/snapshot_session_manager.py` and
`strands/storage/local_file_storage.py`). Given to `Agent(session_manager=...)`, the manager
restores the user's latest snapshot when the agent is built and saves it after each run.

The one thing added is a lock per user. The docs say session management is "designed around a
single live writer per conversation" and that the built-in managers "take no distributed lock":
two live agents on one session "overwrite each other's turns". The service builds a new agent
per request, so two browser tabs of one user would be two live agents: `hold()` runs them one
after the other. One small lock per user who chatted since the process started.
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

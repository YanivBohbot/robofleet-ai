"""The session id of a user's memory: made on the server from the JWT `sub`, not by the client.

Role in the architecture: the isolation boundary between users' memories (ADR-0019). The chat
pipeline calls `session_id()` only after the backend accepted the caller's token, so the `sub` is
the caller's. The raw user id is never stored: the id is `u-` + 32 hex characters of a SHA-256,
only `[a-z0-9-]`, so it is a safe Strands storage key segment (no path separator).

`user_hash()` is the same idea for the maintenance work orders (ADR-0020): who proposed and who
approved a row is stored as 32 hex characters of a SHA-256 of the `sub`, under its own prefix, so
the two hashes cannot be joined with the memory's file names.
"""

import hashlib


def session_id(subject: str) -> str:
    """The Strands session id of one user, from the JWT `sub` of an accepted token."""
    return "u-" + hashlib.sha256(b"memory:" + subject.encode("utf-8")).hexdigest()[:32]


def user_hash(subject: str) -> str:
    """The id of a user in the work-order table, from the JWT `sub` of an accepted token."""
    return hashlib.sha256(b"work-order:" + subject.encode("utf-8")).hexdigest()[:32]

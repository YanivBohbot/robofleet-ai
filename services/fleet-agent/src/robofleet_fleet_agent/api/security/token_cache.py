"""A short memory of the tokens the backend just accepted, so known users skip the pre-auth limit.

Used by `security/access_check.py` around the backend token check (step 3b), and by
`pipeline/chat_pipeline.py`, which forgets a token a tool saw refused. A token accepted in the
last `FLEET_AGENT_TOKEN_CACHE_TTL_S` seconds (default 60, 0 = off) skips both the shared pre-auth
bucket and the backend call. This DELAYS a pre-auth lockout by up to one TTL, never prevents it.

- Stores SHA-256 digests only; an entry expires at min(acceptance + TTL, the JWT `exp`), and a
  hit does not extend it. Bounded (`MAX_ENTRIES`, oldest first).
- `start_check` / `discard` order an acceptance against a revocation with a counter, not a
  clock. The race, the clock detail and the accepted residual risks: ARCHITECTURE.md 4.4.
"""

import time
from collections import OrderedDict
from collections.abc import Callable

MAX_ENTRIES = 4_096


class VerifiedTokenCache:
    """SHA-256 digests of tokens the backend accepted recently, each with its expiry."""

    def __init__(
        self,
        ttl_s: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        max_entries: int = MAX_ENTRIES,
    ) -> None:
        self._ttl_s = ttl_s
        self._clock = clock
        self._wall_clock = wall_clock
        self._max_entries = max_entries
        # Insertion order = acceptance order, so the first key is the oldest accepted.
        self._expires_at: OrderedDict[str, float] = OrderedDict()
        # Digest -> ticket of its latest discard (oldest discard first, bounded).
        self._discarded_at: OrderedDict[str, int] = OrderedDict()
        self._next_ticket = 0

    def __len__(self) -> int:
        return len(self._expires_at)

    def keys(self) -> list[str]:
        """The stored digests (for tests: proves no raw token is kept)."""
        return list(self._expires_at)

    def contains(self, token_hash: str) -> bool:
        """True while the backend's acceptance of this token is still trusted."""
        expires_at = self._expires_at.get(token_hash)
        if expires_at is None:
            return False
        if expires_at <= self._clock():
            del self._expires_at[token_hash]
            return False
        return True

    def start_check(self) -> int:
        """Call just BEFORE asking the backend about a token; pass the ticket to `add`."""
        return self._take_ticket()

    def add(self, token_hash: str, *, ticket: int, expires_at_epoch_s: float | None = None) -> None:
        """Record that the backend has just accepted this token. Call it only after a 200.

        `ticket` comes from `start_check`; `expires_at_epoch_s` is the JWT `exp`, if any.
        """
        if self._ttl_s <= 0:
            return
        discarded = self._discarded_at.get(token_hash)
        if discarded is not None and discarded > ticket:
            return  # refused by a run while this check was in flight: do not trust the 200
        now = self._clock()
        expires_at = now + self._ttl_s
        if expires_at_epoch_s is not None:
            # Read both clocks together; only the remaining delay crosses from one to the other.
            remaining_s = expires_at_epoch_s - self._wall_clock()
            if remaining_s <= 0:
                return  # already expired by its own claim: nothing to remember
            expires_at = min(expires_at, now + remaining_s)
        self._expires_at.pop(token_hash, None)
        self._expires_at[token_hash] = expires_at
        # Drop from the front while the oldest entry has expired or the cache is too big. With
        # `exp` some later entries may expire first; `contains` drops those when it meets them.
        while self._expires_at:
            oldest_key, oldest_expiry = next(iter(self._expires_at.items()))
            if oldest_expiry > now and len(self._expires_at) <= self._max_entries:
                break
            del self._expires_at[oldest_key]

    def discard(self, token_hash: str) -> None:
        """Forget a token the backend has just refused, and refuse acceptances already in flight."""
        self._expires_at.pop(token_hash, None)
        if self._ttl_s <= 0:
            return
        self._discarded_at.pop(token_hash, None)
        self._discarded_at[token_hash] = self._take_ticket()
        while len(self._discarded_at) > self._max_entries:
            self._discarded_at.popitem(last=False)

    def _take_ticket(self) -> int:
        """The next value of the order counter shared by `start_check` and `discard`."""
        self._next_ticket += 1
        return self._next_ticket

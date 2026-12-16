"""A short memory of the tokens the backend just accepted, so known users skip the pre-auth limit.

Role in the architecture: used by `security/access_check.py` around the backend token check
(step 3b), and by `pipeline/steps.py`, which forgets a token a tool saw refused during a run. The
pre-auth limiter is ONE bucket for all callers. With this cache, a token the backend accepted in
the last `FLEET_AGENT_TOKEN_CACHE_TTL_S` seconds (default 60) skips both the pre-auth bucket and
the backend call; only tokens nobody has verified recently draw from that bucket.

This DELAYS a pre-auth lockout by up to one TTL, it does not prevent it: a process flooding
invented tokens still drains the shared bucket, and a real user whose entry has expired then gets
429 until the window frees up. Mitigation: the service listens on 127.0.0.1 only, so only a
process on this machine can flood it (residual risk in ADR-0017).

What it stores, and what it does not:
- only the SHA-256 hex digest of a token (`rate_limits.caller_key`), never the token;
- each entry expires at min(acceptance + TTL, the JWT's own `exp`). A hit does not extend it, so
  a token is asked about again at least once per TTL however often it is used, and never trusted
  past its own expiry. The `exp` is wall-clock time; it is turned into a delay ("expires in N s")
  with `time.time()` and added to the monotonic clock read at the same moment, so a wall-clock
  jump later cannot stretch an entry. A missing or invalid `exp` is ignored (TTL only);
- at most `max_entries` entries; past that, the oldest accepted one is evicted first;
- a token a tool later sees refused (a 401 during the run) is removed at once (`discard`);
- a race: request A starts checking a token, request B's run sees it refused and discards it,
  then A's check (sent before the revocation) comes back 200. `add` ignores an acceptance whose
  check STARTED before the latest discard of that digest. The order is a counter
  (`start_check` hands out tickets, `discard` takes one), not a clock, so two events in the same
  clock tick are still ordered. The discard markers are bounded like the entries (oldest first).

Residual risks, accepted and documented in ADR-0017:
- a token revoked inside its TTL can still reach the model for up to TTL seconds if the run
  calls no backend tool (every tool call sends the token to the backend, which refuses it, and
  that removes it from here);
- a user DEMOTED inside the TTL (the backend would now answer 403) keeps reaching the model for
  up to TTL seconds. A 403 is not removed from here: every tool call still gets the backend's 403,
  so no data leaks; the cost is model calls, still capped by the per-user and global limits.
TTL 0 turns the cache off.

Contents:
- `MAX_ENTRIES`: the default bound on stored digests (and on discard markers).
- `VerifiedTokenCache`: the cache:
  - `contains`: is this digest's acceptance still trusted;
  - `start_check`: a ticket taken just before asking the backend;
  - `add`: record an acceptance (unless discarded meanwhile, or already expired);
  - `discard`: forget a refused token and refuse acceptances already in flight;
  - `keys`, `__len__`: for tests; `_take_ticket`: the order counter.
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

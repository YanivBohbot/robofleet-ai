"""In-memory sliding-window rate limits (one process; a restart resets them).

The cost guard of the HTTP layer, four separate limiters: per token (step 2), pre-auth for all
callers (3b), per user (3d) and the process-wide model budget (3g). A token is never a
key, only its SHA-256. Why four, and the residual lockout risk: `ARCHITECTURE.md`, section 4.4.

- Memory is bounded: idle keys are pruned, and past `MAX_KEYS` the oldest key is evicted.
"""

import hashlib
import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable

WINDOW_S = 60.0
MAX_KEYS = 10_000
GLOBAL_KEY = "global"


def caller_key(token: str) -> str:
    """The SHA-256 hex digest of a token: the per-token key, never the token itself."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class RateLimiter:
    """A sliding-window limit of `limit_per_minute` hits per key, in memory."""

    def __init__(
        self,
        limit_per_minute: int,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = MAX_KEYS,
    ) -> None:
        self._limit = limit_per_minute
        self._clock = clock
        self._max_keys = max_keys
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()

    def check(self, key: str) -> float | None:
        """Record one request. None if allowed, else the seconds to wait (Retry-After)."""
        now = self._clock()
        hits = self._hits.get(key)
        if hits is None:
            hits = deque()
            self._hits[key] = hits
        self._hits.move_to_end(key)
        while hits and hits[0] <= now - WINDOW_S:
            hits.popleft()
        if len(hits) >= self._limit:
            return max(hits[0] + WINDOW_S - now, 0.0)
        hits.append(now)
        self._prune(now)
        return None

    def _prune(self, now: float) -> None:
        """Drop idle keys, then evict the least recently used ones past `max_keys`."""
        # The least recently used keys come first: drop idle ones, then cap the size.
        while self._hits:
            oldest_key, oldest_hits = next(iter(self._hits.items()))
            idle = not oldest_hits or oldest_hits[-1] <= now - WINDOW_S
            if idle or len(self._hits) > self._max_keys:
                del self._hits[oldest_key]
                continue
            break


def retry_after_header(seconds: float) -> str:
    """The `Retry-After` value: whole seconds, at least 1."""
    return str(max(1, math.ceil(seconds)))

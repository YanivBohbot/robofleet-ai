"""In-memory sliding-window rate limits (one process; a restart resets them).

The cost guard of the HTTP layer, four separate limiters: per token (step 2), pre-auth for all
callers (3b'), per user (3d) and the process-wide model budget (3g). Keys are SHA-256 hashes,
never a token. Why four, and the residual lockout risk: `ARCHITECTURE.md`, section 4.4.

- `jwt_subject` decodes the JWT payload WITHOUT checking the signature: it is trusted only after
  the backend accepted the token (per-user bucket, whose memory is loaded).
- Memory is bounded: idle keys are pruned, and past `MAX_KEYS` the oldest key is evicted.
"""

import base64
import hashlib
import json
import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable

WINDOW_S = 60.0
MAX_KEYS = 10_000
GLOBAL_KEY = "global"
MAX_JWT_PAYLOAD_CHARS = 4096
MAX_SUBJECT_CHARS = 256


def caller_key(token: str) -> str:
    """The SHA-256 hex digest of a token: the per-token key, never the token itself."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _jwt_claims(token: str) -> dict[str, object] | None:
    """The payload of a JWT, decoded WITHOUT checking the signature; None if it is not one.

    Only called after the backend has accepted the token, so the backend has already verified the
    signature of these exact bytes. Never used to decide what the caller may see in the fleet; its
    `sub` does select whose conversation memory is loaded (`jwt_subject` below).
    """
    segments = token.split(".")
    if len(segments) != 3:
        return None
    payload = segments[1]
    if not payload or len(payload) > MAX_JWT_PAYLOAD_CHARS:
        return None
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    # binascii.Error, UnicodeDecodeError and JSONDecodeError are ValueErrors; RecursionError comes
    # from deeply nested JSON ("[[[[...").
    except (ValueError, RecursionError):
        return None
    if not isinstance(claims, dict):
        return None
    return claims


def jwt_expiry(token: str) -> float | None:
    """The `exp` claim (Unix seconds, wall clock) of an accepted JWT; None if missing or invalid.

    Used only to SHORTEN how long `security/token_cache.py` trusts the token, never to extend it.
    """
    claims = _jwt_claims(token)
    if claims is None:
        return None
    expiry = claims.get("exp")
    # bool is an int subclass: `"exp": true` is not a time.
    if isinstance(expiry, bool) or not isinstance(expiry, int | float):
        return None
    if not math.isfinite(expiry):
        return None
    return float(expiry)


def jwt_subject(token: str) -> str | None:
    """The `sub` claim of an accepted JWT; None if there is none.

    Two uses, both only AFTER the backend accepted the token (step 3c, `security/access_check.py`):
    grouping a user's tokens into one rate-limit bucket, and choosing whose conversation memory is
    loaded (`memory/session_ids.py`, ADR-0019). Before that check the `sub` is attacker-chosen.
    """
    claims = _jwt_claims(token)
    if claims is None:
        return None
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject or len(subject) > MAX_SUBJECT_CHARS:
        return None
    return subject


def user_key(token: str) -> str:
    """The per-user bucket key: a hash of the JWT `sub`, else of the token (namespaced)."""
    subject = jwt_subject(token)
    if subject is None:
        return "token:" + caller_key(token)
    return "sub:" + hashlib.sha256(b"sub:" + subject.encode("utf-8")).hexdigest()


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

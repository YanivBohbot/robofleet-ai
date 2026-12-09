"""In-memory sliding-window rate limits (one process; a restart resets them).

Three separate limiters guard the OpenAI spend (see `api.py` for where each one applies):
- per token, before anything else: key = SHA-256 of the bearer token (never the token itself).
  It is cheap and stops one client from flooding the backend check;
- per user, once the backend has accepted the token: key = SHA-256 of the JWT `sub` claim (the
  user id), so logging in again to get a fresh token does not reset the user's budget. If the
  token is not a decodable JWT, the key falls back to the token hash;
- process-wide, just before the LLM is called: one shared key, a cost ceiling for all callers.

Memory is bounded: idle keys are pruned, and past `MAX_KEYS` keys the oldest one is evicted.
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
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def jwt_subject(token: str) -> str | None:
    """The `sub` claim of a JWT, decoded WITHOUT checking the signature; None if there is none.

    Only for grouping a user's tokens into one rate-limit bucket, and only called after the
    backend has accepted the token, so the backend has already verified the signature of these
    exact bytes. Never used to decide what the caller may see or do.
    """
    segments = token.split(".")
    if len(segments) != 3:
        return None
    payload = segments[1]
    if not payload or len(payload) > MAX_JWT_PAYLOAD_CHARS:
        return None
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except ValueError:  # binascii.Error, UnicodeDecodeError and JSONDecodeError included
        return None
    if not isinstance(claims, dict):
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
        # The least recently used keys come first: drop idle ones, then cap the size.
        while self._hits:
            oldest_key, oldest_hits = next(iter(self._hits.items()))
            idle = not oldest_hits or oldest_hits[-1] <= now - WINDOW_S
            if idle or len(self._hits) > self._max_keys:
                del self._hits[oldest_key]
                continue
            break


def retry_after_header(seconds: float) -> str:
    return str(max(1, math.ceil(seconds)))

"""Deterministic identifiers and timestamps (plan: determinism rules).

`event_id` is a real UUIDv7 (RFC 9562): its 48-bit time field is the event's occurred_at in Unix
milliseconds, so ids still sort by time. Its 74 random bits come from a seeded NumPy generator
instead of the OS, so the same seed gives the same ids. The engine adds the boot epoch to that
seed when there is one (ADR-0018), so a restarted run gets new ids. No UUID library is needed.
"""

import uuid
from datetime import UTC, datetime, timedelta

import numpy as np

_UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MS = timedelta(milliseconds=1)


def unix_ms(instant: datetime) -> int:
    """Exact Unix milliseconds (integer arithmetic, no float timestamp)."""
    return (instant - _UNIX_EPOCH) // _MS


def uuid7(timestamp_ms: int, rng: np.random.Generator) -> str:
    """Build a UUIDv7 from a millisecond timestamp and seeded random bits."""
    if not 0 <= timestamp_ms < 1 << 48:
        raise ValueError("timestamp_ms must fit in 48 bits")
    rand_a = int(rng.integers(0, 1 << 12))
    rand_b = int(rng.integers(0, 1 << 62))
    value = (timestamp_ms << 80) | (0x7 << 76) | (rand_a << 64) | (0b10 << 62) | rand_b
    return str(uuid.UUID(int=value))


def rfc3339_ms(instant: datetime) -> str:
    """UTC timestamp with exactly 3 fractional digits, e.g. 2026-12-06T11:30:00.250Z."""
    utc = instant.astimezone(UTC)
    return f"{utc:%Y-%m-%dT%H:%M:%S}.{utc.microsecond // 1000:03d}Z"

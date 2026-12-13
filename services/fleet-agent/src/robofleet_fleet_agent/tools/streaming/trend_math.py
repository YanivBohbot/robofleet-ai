"""Turn a window of telemetry samples into a small trend summary. Pure functions, no I/O.

Role in the architecture: the analytics step of the `get_telemetry_trend` tool. The model gets
numbers computed here (first, last, min, max, change, change per minute), not thousands of raw
samples: fewer tokens, and no arithmetic left to the model.
"""

from collections import Counter
from collections.abc import Callable, Sequence
from typing import Any

from .kafka_reader import TelemetrySample


def _series_summary(
    samples: Sequence[TelemetrySample], pick: Callable[[TelemetrySample], float | None]
) -> dict[str, Any] | None:
    points = [
        (sample.timestamp_ms, value) for sample in samples if (value := pick(sample)) is not None
    ]
    if not points:
        return None
    values = [value for _, value in points]
    first_ms, first = points[0]
    last_ms, last = points[-1]
    span_min = (last_ms - first_ms) / 60_000
    change = last - first
    return {
        "first": round(first, 1),
        "last": round(last, 1),
        "min": round(min(values), 1),
        "max": round(max(values), 1),
        "change": round(change, 1),
        "change_per_minute": round(change / span_min, 2) if span_min > 0 else None,
        "samples": len(points),
    }


def summarize_trend(samples: Sequence[TelemetrySample]) -> dict[str, Any]:
    """Battery and temperature trends plus the statuses seen, over the samples (oldest first)."""
    statuses = Counter(sample.operational_status or "UNKNOWN" for sample in samples)
    span_s = (samples[-1].timestamp_ms - samples[0].timestamp_ms) / 1000 if samples else 0.0
    return {
        "sample_count": len(samples),
        "window_covered_s": round(span_s, 1),
        "battery_percentage": _series_summary(samples, lambda s: s.battery_percentage),
        "temperature_c": _series_summary(samples, lambda s: s.temperature_c),
        "operational_status_counts": dict(sorted(statuses.items())),
    }

"""The limits of the consume loop: commits, retries, deadlines, and how long a retry waits."""

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class WorkerOptions:
    # Commit after this many processed records or this much time, whichever comes first, plus on
    # shutdown and on partition revoke.
    commit_every_records: int = 100
    commit_interval_s: float = 1.0
    # Store or DLQ outage: exponential backoff, bounded, the same for the dedupe check and the
    # history insert of a batch, the DLQ send, and the live write of one record (`retry_delay`).
    # Each wait is 200 ms x 2^n plus up to `retry_jitter_ratio` of itself (H4, ADR-0006: spreads
    # the retries of several workers), capped at 5 s. The default budget is 7 waits (at most
    # 0.3 + 0.6 + 1.2 + 2.4 + 4.8 + 5 + 5 = 19.3 s) plus up to 8 timeouts (5 s for Redis and
    # MongoDB; 5 s delivery timeout + 1 s margin for the DLQ), so about 60 s, or 67 s for the DLQ,
    # at worst. A batch can hold many slow records, so it is bounded by `batch_deadline_s` instead.
    retry_initial_delay_s: float = 0.2
    retry_max_delay_s: float = 5.0
    retry_max_attempts: int = 8
    retry_jitter_ratio: float = 0.5
    # Per-batch deadline, counted from the start of the batch (so the history insert is inside it)
    # and checked between live writes, and again before a rejected live write's DLQ send: past it,
    # the rest of the batch is rewound and the loop goes back to consume(). Worst case between two
    # consume() calls (and two health beats): the deadline + one retry chain, the longest being the
    # DLQ's (150 + 67 = 217 s); the chains before the live writes (dedupe 60 + insert 60 + DLQ 67 =
    # 187 s) end with an immediate rewind once past the deadline. The liveness monitor (H5) adds,
    # per iteration, the lag query `caught_up()` before the batch (local calls plus at most ONE
    # OffsetFetch, `lag_query_timeout_s` = 5 s) and, only when the iteration so far took under
    # `LivenessMonitor.stall_after_s` (1 s), one round after it (one ZRANGEBYSCORE, then moves
    # until its 2 s budget, one call in flight: at most about 7 s with the 5 s Redis timeout).
    # Worst case: max(0.2 s poll + 5 + 217, 1 + 7) = about 222 s, plus ONE commit of at most 60 s
    # (`kafka_consumer.CALL_DEADLINE_S`, past it the worker exits) = about 282 s, or 287 s for the
    # health file, touched at most every 5 s. Only one: the deadline is checked before each record,
    # and a failed commit restarts the commit cadence, so no second one follows it directly. It
    # stays under the consumer's max.poll.interval.ms (300 s), so the group never evicts a worker
    # slowly working through an outage. It is over the liveness probe's 240 s (Helm
    # `healthMaxAgeSeconds.liveness`), but the kubelet restarts the pod at the third failure in a
    # row, 30 s apart, so not before 300 s. A poll has its own 60 s (it runs the commit of a
    # revoke), so the health file is touched before and after it. The idle probe (about 10 s) runs
    # only when a poll returned nothing, so it never adds to a batch.
    batch_deadline_s: float = 150.0
    # After a stop request, how long the batch in hand may go on with its live writes (its
    # documents are already written, so finishing avoids duplicates on redelivery). Bounded, so a
    # slow but answering Redis cannot push the shutdown past Kubernetes' 30 s grace period: this
    # budget + one call in flight (5 s timeout) + the final commit and the closes.
    stop_finish_budget_s: float = 10.0
    # Minimum time between two touches of the health file.
    health_interval_s: float = 5.0
    # Minimum time between two "worker stats" log lines (the counters of the stop log).
    stats_interval_s: float = 60.0


def retry_delay(attempt: int, options: WorkerOptions, rand: Callable[[], float]) -> float:
    """The wait after failed attempt `attempt` (1-based): 200 ms x 2^(attempt-1) by default, plus
    up to `retry_jitter_ratio` of itself (`rand()` in [0, 1)), never above `retry_max_delay_s`."""
    exponent = min(attempt - 1, 32)  # past the cap anyway; keeps the float small
    base = min(options.retry_initial_delay_s * 2.0**exponent, options.retry_max_delay_s)
    return min(base * (1 + options.retry_jitter_ratio * rand()), options.retry_max_delay_s)

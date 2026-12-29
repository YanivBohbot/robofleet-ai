# ADR-0006: At-least-once delivery with idempotent consumers, retries and DLQ

- **Status:** Accepted (2026-12-06); amended 2026-12-22 (Phase 2 decision D4, see "Amendment" below)
- **Date:** 2026-12-06
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 1 (commit after processing), Phase 2 (dedupe: step H3; DLQ, retries with jitter: step H4, both implemented in the telemetry worker)

## Context and problem
Consumers crash, rebalance and get redelivered records. Exactly-once delivery across Kafka **and** external stores (Mongo, Redis, Postgres) isn't available without end-to-end transactional guarantees we don't have.

## Decision
- **Producers:** `acks=all` with idempotence enabled. This prevents duplicates from producer retries only.
- **Consumers:** commit offsets **after** side effects succeed, which gives at-least-once.
- **Idempotency:**
  - Telemetry: Redis `SET NX dedupe:v1:{event_id} EX 900`, plus a `sequence` guard on the live state. Residual history duplicates after a crash between the Mongo insert and the commit are **accepted and documented**.
  - Business events: Postgres unique `event_id` (or `processed_events`) in the same transaction as the side effect.
- **Errors:** non-retryable errors (schema invalid, unknown MAJOR) go straight to `dlq.<group>` with error headers. Retryable errors get exponential backoff with jitter (200 ms × 2^n, cap 5 s, max 5 attempts) and then go to the DLQ.
- **Backpressure:** pause/resume partitions based on buffer watermarks.

## Alternatives
- **Kafka transactions / EOS:** exactly-once only for Kafka→Kafka (read-process-write); they don't cover Mongo or Redis.
- **At-most-once (commit before processing):** loses data on crash.
- **Non-blocking retry topics:** better isolation, but more topics and reordering. Postponed until measured need.

## Consequences
- **Pros:** simple, honest guarantees; safe replays (DLQ replay keeps `event_id`).
- **Cons:** dedupe state to operate; rare telemetry duplicates.
- **Risks:** a blocking retry stalls a partition. Mitigated by the bounded attempts and the DLQ.

## Amendment 2026-12-22: halt on retry exhaustion, DLQ only for record-caused errors (Phase 2 decision D4)

Owner decision D4 of the [Phase 2 plan](../../roadmap/phase-2-plan.md), implemented in the telemetry worker by step H4. It replaces the "**Errors**" bullet of the Decision above:

- **The DLQ is only for errors caused by the record:** invalid records (undecodable, not an object, unknown MAJOR, schema-invalid, non-finite number, `aggregate_id` ≠ `robot_id`, too large, not BSON-encodable) and writes a store refuses for good (MongoDB document codes 2, 121, 10334; Redis `WRONGTYPE` or a reply outside the script's protocol). They go to `dlq.<group>` with the original key, value bytes and headers, plus error headers, and the worker carries on. A letter too large for the DLQ (e.g. a compressed record that decompresses to megabytes) goes as a stub without its value, so it can never halt the worker on every restart.
- **An error that refuses every record is never dead-lettered** (security review of H4): Redis `NOPERM`, a Lua runtime error, `NOSCRIPT` or an unknown error code halt the worker (exit 1), and `BUSY`, `LOADING`, `MASTERDOWN`, `CLUSTERDOWN`, `TRYAGAIN` are retried like an outage. Otherwise a broken environment would drain the whole stream into the DLQ.
- **Retryable errors (an outage) never go to the DLQ.** They get exponential backoff, 200 ms × 2^n **plus up to 50 % jitter**, capped at 5 s, for **8 attempts** (not 5: the budget had to cover 5 s client timeouts and still stay far under `max.poll.interval.ms`). When the budget is spent, the worker **halts** (exit 1) without committing past the failure, and the restarted process resumes there. Why: an outage is not the record's fault. Dead-lettering during an outage would empty the stream into the DLQ and break per-robot ordering.
- **A failed DLQ produce** is retried with the same backoff, then halts **without committing** that record's offset. An offset is committed only after its DLQ delivery report (`acks=all`).
- **Unknown event types** are ignored, not dead-lettered (the topic may carry future types). An unexpected exception (a bug) halts the worker (exit 1); it is never dead-lettered either.
- **A dead-lettered record gets no dedupe mark**, so a replay after the fix is processed once.
- **The telemetry dedupe key** is `dedupe:v1:{robot_id}:{event_id}` holding the event's digest (step H3, security review), not the global `dedupe:v1:{event_id}` = `1` written above.

Consequence for the risk above: a blocking retry stalls a partition only for a bounded time, and then the worker stops visibly instead of draining records into the DLQ.

## Amendment 2026-12-29: a stuck Kafka client halts the worker

After a Kafka stall of about 11 s, the telemetry worker froze for good inside a synchronous commit: a fault of librdkafka 2.16.0 (cause, evidence and limits: [worker README](../../../services/telemetry-worker/README.md#when-the-kafka-client-is-stuck)). Implemented in the telemetry worker:

- **Every Kafka consumer call has a deadline (60 s).** Past it, the worker **halts** (exit 1) without calling the library again. This is not a failed commit, which stays non-fatal: nobody knows whether this one was done, and the client can no longer be used.
- **An idle worker checks its own connection** after 60 s without a record. It halts only if its client stays cut off for 60 s while a fresh client reaches Kafka. When both fail it is an outage, and it keeps waiting.
- **The process is replaced, not the consumer.** A second consumer in the same process could leave the first one alive in the group, holding its partitions.
- **At-least-once is unchanged:** the next process starts from the last committed offset, and dedupe drops what was already done.

Cost: a Kafka outage longer than 60 s with a commit in flight now ends the worker too, so **the worker needs a supervisor** (the kubelet, or `pnpm demo`), and its partitions stay unread until the dead member's session ends (up to 45 s).

## Acceptance criteria
- Replaying the same batch twice creates no duplicate lifecycle rows.
- A poison message lands in the DLQ while later records on that partition are processed.
- A worker killed mid-batch loses no committed events.

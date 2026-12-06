# ADR-0006: At-least-once delivery with idempotent consumers, retries and DLQ

- **Status:** Accepted (2026-12-06)
- **Date:** 2026-12-06
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 1 (commit after processing), Phase 2 (dedupe, DLQ, retries)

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

## Acceptance criteria
- Replaying the same batch twice creates no duplicate lifecycle rows.
- A poison message lands in the DLQ while later records on that partition are processed.
- A worker killed mid-batch loses no committed events.

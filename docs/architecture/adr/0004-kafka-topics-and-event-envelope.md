# ADR-0004: Kafka topic design and versioned event envelope

- **Status:** Accepted (2026-12-06)
- **Date:** 2026-12-06
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 1 (telemetry), 2 (lifecycle), 4 (others)

## Context and problem
About 21 event types need ordering, retention and consumer-isolation rules. One topic per type breaks per-aggregate ordering (for example, connected/disconnected for the same robot would land on different topics) and multiplies the operational overhead.

## Decision
- **Group by aggregate stream and by volume/retention profile, and key by aggregate ID.** Topics: `robot.telemetry.v1`, `robot.lifecycle.v1`, `ops.alerts.v1`, `ops.incidents.v1`, `mission.events.v1`, `control.commands.v1`, plus `dlq.<group>`. Partitions, retention and consumer groups are in [event-architecture.md](../event-architecture.md).
- **Envelope:** `event_id` (UUIDv7), `event_type`, `schema_version` (MAJOR.MINOR), `occurred_at` (UTC), `producer`, `correlation_id`, `causation_id`, `aggregate_type`, `aggregate_id` (= key), optional `aggregate_version` and `traceparent`, and `payload`.
- **Ordering** is guaranteed only per key within a topic. Consumers that look across topics use `aggregate_version` and `occurred_at`.
- **The topic suffix `.vN` changes only for breaking changes**, with a dual-publish period.

## Alternatives
- **One topic per event type:** simple routing, but loses ordering and multiplies topics.
- **A single `robot.events` topic:** mixes 24 h telemetry retention with 30 d business events.
- **Avro/Protobuf + Schema Registry:** compact and enforced, but extra infra (see ADR-0005).

## Consequences
- **Pros:** correct per-robot ordering; retention fits each volume profile; a small topic count.
- **Cons:** consumers filter by `event_type`; the target partition counts must be chosen up front, because adding partitions re-maps keys.
- **Risks:** a hot partition if one robot floods. Mitigated by producer-side rate limits and per-robot quotas at the gateway (P6).

## Acceptance criteria
[asyncapi.yaml](../../contracts/asyncapi.yaml) describes every topic. The golden fixtures validate in both languages. A topic-creation script sets partitions and retention explicitly (auto-create is disabled).

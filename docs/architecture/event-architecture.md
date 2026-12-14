# Event Architecture

> **Status:** Proposed (Phase 0). The envelope and the robot event schemas are **implemented** as contracts in [`packages/event-contracts`](../../packages/event-contracts/README.md). **`robot.telemetry.v1` is implemented** (Phase 1, created by `kafka-init` in [compose](../../infrastructure/compose/compose.yaml) and checked by its smoke test). Other topics are created with the phase that first uses them. Last updated 2026-12-06.
> Decision records: [ADR-0004](adr/0004-kafka-topics-and-event-envelope.md), [ADR-0005](adr/0005-json-schema-contracts-and-codegen.md), [ADR-0006](adr/0006-at-least-once-idempotent-consumers.md), [ADR-0013](adr/0013-kafka-clients-and-broker.md). Machine-readable spec: [asyncapi.yaml](../contracts/asyncapi.yaml).

## 1. Principles

1. **Topics group event types by aggregate stream and by volume/retention profile.** They are not one-per-event-type. Events that must stay ordered relative to each other share a topic and a key.
2. **The message key is the aggregate ID.** Kafka guarantees order only **within a partition**, and a key always maps to the same partition (as long as the partition count doesn't change).
3. **Kafka is a data plane and an audit log, never a control loop.** `command.*` events record what happened. The commands themselves use the direct robot channel ([ADR-0008](adr/0008-control-plane-and-safety-controller.md)).
4. **Delivery is at-least-once, and every consumer is idempotent.** We don't claim exactly-once ([ADR-0006](adr/0006-at-least-once-idempotent-consumers.md)).
5. **Contracts come first.** Every message validates against a JSON Schema shared by TS and Python.

## 2. Event taxonomy → topics

| Topic | Event types | Key | Partitions (local / target) | Retention | Cleanup | Phase |
|---|---|---|---|---|---|---|
| `robot.telemetry.v1` | robot.telemetry.received, robot.heartbeat.received | robot_id | 3 / 12 | 24 h | delete | 1 |
| `robot.lifecycle.v1` | robot.registered, robot.connected, robot.disconnected, robot.status.changed | robot_id | 3 / 6 | 7 d | delete | 2 |
| `ops.alerts.v1` | robot.anomaly.detected, alert.triggered | robot_id | 3 / 6 | 14 d | delete | 4 |
| `ops.incidents.v1` | incident.created, incident.resolved | incident_id | 3 / 6 | 30 d | delete | 4 |
| `mission.events.v1` | mission.created, mission.assigned, mission.started, mission.completed, mission.failed, mission.cancelled (+ proposed mission.interrupted, mission.resumed) | mission_id | 3 / 6 | 30 d | delete | 4 |
| `control.commands.v1` | command.requested, command.accepted, command.rejected, command.executed, command.failed | robot_id | 3 / 6 | 30 d | delete | 4 |
| `dlq.<consumer-group>` | any record that failed in that group | original key | 1 | 14 d | delete | 2 |

**Why heartbeats share the telemetry topic:** they share the key and the ordering with telemetry. A separate topic would mean consuming and joining twice for liveness. Their volume (1 Hz) is small next to telemetry (up to 10–20 Hz).

**Why commands are keyed by robot_id and not command_id:** the order of commands *per robot* matters for audit replay. For example, a STOP has to be read after the MOVE it cancels.

**Why missions are keyed by mission_id:** a mission's transitions must stay ordered. Ordering across missions doesn't matter. Mission events and command events for the same robot sit on different topics, so consumers that correlate them use `aggregate_version` and `occurred_at` and must tolerate reordering.

**Partition counts:** a partition count caps the parallelism of a consumer group. Locally, 3 partitions is enough to show rebalancing. The targets are sized for L2 (10k events/s) and will be checked against the Phase 8 benchmarks. Adding partitions later **re-maps keys**, which breaks per-key ordering during the transition, so the target counts are set up front in the topic-creation script.

## 3. Envelope

Fields (schema: [`envelope.v1.schema.json`](../../packages/event-contracts/schemas/envelope.v1.schema.json)):

| Field | Required | Notes |
|---|---|---|
| `event_id` | ✅ | UUID (v7 recommended: time-ordered, index-friendly). The idempotency key. |
| `event_type` | ✅ | e.g. `robot.telemetry.received` |
| `schema_version` | ✅ | `MAJOR.MINOR`. Consumers accept a known MAJOR and ignore unknown fields. |
| `occurred_at` | ✅ | Producer clock (robot or sim clock), RFC 3339 UTC with `Z` |
| `producer` | ✅ | `{service, instance_id, version}` |
| `correlation_id` | ✅ | Ties together one logical flow (HTTP request → events → logs) |
| `causation_id` | — | The event or request that directly caused this one; null for root events |
| `aggregate_type`, `aggregate_id` | ✅ | `aggregate_id` equals the Kafka key |
| `aggregate_version` | — | Monotonic per aggregate (missions, commands) |
| `traceparent` | — | W3C trace context (Phase 8 OTel), also copied to a Kafka header |
| `payload` | ✅ | Event-specific |

Example: [`examples/valid/robot.telemetry.received.json`](../../packages/event-contracts/examples/valid/robot.telemetry.received.json).

**Kafka headers:** `event_type`, `schema_version` and `correlation_id` are duplicated as headers, so routers and DLQ tools can work without parsing the body. The body stays the source of truth.

## 4. Producers and consumer groups

| Producer | Topics | Settings |
|---|---|---|
| python-simulator (MVP) → Robotics Gateway (P6) | robot.telemetry.v1 | `acks=all`, idempotence on, `linger.ms≈5–20`, compression `lz4` or `zstd` (to benchmark). **Implemented** (P1-09, `KafkaSink`): classic `Producer`, `acks=all`, idempotence on, `linger.ms=5`, no compression yet, key `robot_id`, headers `event_type` / `schema_version` / `correlation_id`; a run fails if any message is undelivered at close |
| telemetry-worker | robot.lifecycle.v1, dlq.telemetry-ingest | same |
| backend modules (P4) | mission/control/incident topics | **only through the transactional outbox relay** |

| Consumer group | Service | Topics | Commit | Idempotency |
|---|---|---|---|---|
| `telemetry-ingest` | telemetry-worker | robot.telemetry.v1 | after Mongo + Redis writes | Redis `SET NX event_id` + `(boot_epoch, sequence)` guard (ADR-0018) |
| `fleet-lifecycle` | backend fleet | robot.lifecycle.v1 | after the Postgres tx | PK on `event_id` |
| `realtime-{instance}` | backend realtime | telemetry + lifecycle | none (starts at latest; ephemeral) | n/a (latest-wins conflation) |
| `incident-engine` (P4) | backend incident | lifecycle, alerts | after the tx | `processed_events` |
| `analytics` (P4+) | analytics svc | missions, commands, incidents | after the write | upsert by `event_id` |

**Why `realtime` uses a group per instance:** in a shared consumer group, each backend instance would get only *some* partitions and therefore only some robots. Clients connected to that instance would miss the others. A unique group per instance gives broadcast semantics. Its cost is that every instance reads the full topic (fine for N ≤ a few instances; beyond that, add a downsampled `robot.state` topic).

## 5. Failures, retries and the DLQ

```mermaid
flowchart TD
  R[record] --> P{process}
  P -- ok --> CM[commit]
  P -- "non-retryable<br/>schema invalid · unknown MAJOR · unknown robot (P2)" --> DLQ["publish to dlq.{group}<br/>headers: error.class, error.message, original topic/partition/offset, failed_at"] --> CM
  P -- "retryable<br/>DB timeout · broker unavailable" --> B{"attempt < 5?"}
  B -- yes --> W["sleep backoff<br/>base 200 ms × 2^n + jitter, cap 5 s"] --> P
  B -- no --> DLQ
```

- Retries **block the partition** they happen on. That's acceptable because retryable errors usually hit every partition at once (the DB is down). The total backoff stays well under `max.poll.interval.ms`.
- **Pause/resume** is used for sustained downstream slowness (backpressure) instead of piling up retries.
- **Retry topics** (non-blocking retries) are not added until blocking retries become a measured problem.
- **DLQ replay (Phase 2):** a CLI script re-publishes selected DLQ records to the original topic after a fix, keeping their original `event_id`. Idempotency makes the replay safe.
- **Poison message test:** an invalid record lands in the DLQ, and the next valid record on the same partition is still processed.

## 6. Flow: disconnection and recovery

```mermaid
sequenceDiagram
  participant S as Simulator (robot-3)
  participant K as Kafka
  participant W as telemetry-worker
  participant R as Redis
  participant B as Backend
  participant U as Browser
  S->>K: heartbeat seq=600 (t=60.0 s)
  K->>W: consume
  W->>R: last_seen[robot-3]=60.0 s
  Note over S: scenario injects network_drop 30 s
  W->>W: watermark advances from other robots' events
  W->>R: connectivity=STALE (watermark - 60.0 > 3 s)
  W->>K: robot.disconnected (watermark - 60.0 > 10 s)
  K->>B: fleet-lifecycle: insert lifecycle row (PK event_id)
  K->>B: realtime: push OFFLINE
  B-->>U: robot-3 OFFLINE
  S->>K: heartbeat seq=601 (t=90.0 s)
  K->>W: consume
  W->>R: connectivity=ONLINE
  W->>K: robot.connected (offline_duration_s≈30)
  K->>B: lifecycle row + realtime push
  B-->>U: robot-3 ONLINE
```

**Event-time watermark:** the monitor compares each robot's last heartbeat with the **newest `occurred_at` seen on the partitions this instance owns**, not with the wall clock. If the worker was down for 5 minutes, the backlog replays and no robot looks stale, because its heartbeats arrive in the same stream.
- **Edge case:** if *every* robot on a partition goes silent, the watermark stops advancing. To handle that, a wall-clock fallback is applied once consumer lag is about 0, since only then is the stream known to be current. This is detailed in [ADR-0012](adr/0012-reliability-baseline.md).
- **Simplification:** to keep things simple, the watermark is global per worker instance in the MVP, not per partition. This is safe with one instance; Phase 2 decides on per-partition tracking before running multiple instances.

## 7. Schema evolution

| Change | Compatibility | Procedure |
|---|---|---|
| Add an optional field | backward + forward | bump MINOR; old consumers ignore it (tolerant reader) |
| Add an enum value | forward only if consumers default unknown values | bump MINOR; consumers must map unknown values to `UNKNOWN`/ignore |
| Rename or remove a field, change a type or unit | breaking | new `vN+1` schema; dual-publish `vN` and `vN+1` (new topic suffix if needed) until consumers migrate; then retire |

CI (Phase 1) checks that the generated code is current and that all fixtures pass in both languages. A compatibility checker against the previous MAJOR comes later.

## 8. Patterns used, and why

| Pattern | Problem it solves here | Alternative | Operational cost | Phase |
|---|---|---|---|---|
| Pub/sub + consumer groups | Independent readers of telemetry (ingest, realtime) | Point-to-point HTTP | Broker to operate | 1 |
| Partitioning by aggregate | Per-robot ordering with parallelism | Single partition (no scale) | Rebalancing; hot keys | 1 |
| Idempotent consumers | Redelivery under at-least-once | Exactly-once tx (doesn't cover Mongo/Redis) | Dedup state/TTL | 2 |
| DLQ + backoff | Poison messages and transient failures | Drop / crash loop | DLQ monitoring + replay tooling | 2 |
| Backpressure (pause/resume) | Slow Mongo must not crash the worker | Unbounded buffering (OOM) | Lag grows (visible) | 2 |
| Transactional outbox | Dual write (DB + Kafka) for business events | Publish after commit (can lose events); CDC/Debezium (more infra) | Relay process + outbox table cleanup | 4 |
| Saga (orchestrated) | Mission assignment spanning Mission + Control + robot ack | 2PC (not available across Kafka/robots) | Compensation logic | 4–5 |
| CQRS read models | Live state and analytics need shapes different from the write model | Query write DB directly | Eventual consistency, rebuild jobs | 1 (live), 4+ |
| Correlation IDs / tracing | Following one flow across services | Log grepping | Context propagation everywhere | 1 / 8 |

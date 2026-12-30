# Event Architecture

> **Status:** Proposed (Phase 0). The envelope and the robot event schemas are **implemented** as contracts in [`packages/event-contracts`](../../packages/event-contracts/README.md). **`robot.telemetry.v1` is implemented** (Phase 1, created by `kafka-init` in [compose](../../infrastructure/compose/compose.yaml) and checked by its smoke test), and so is **`dlq.telemetry-ingest`** with the telemetry worker's DLQ (Phase 2 step H4, 2026-12-22, §5). The liveness monitor's **STALE and OFFLINE in Redis** are implemented (Phase 2 step H5, 2026-12-23, §6); its lifecycle events on `robot.lifecycle.v1` are still proposed (H6). Other topics are created with the phase that first uses them. Last updated 2026-12-23.
> Decision records: [ADR-0004](adr/0004-kafka-topics-and-event-envelope.md), [ADR-0005](adr/0005-json-schema-contracts-and-codegen.md), [ADR-0006](adr/0006-at-least-once-idempotent-consumers.md), [ADR-0013](adr/0013-kafka-clients-and-broker.md), [ADR-0022](adr/0022-liveness-monitor-and-lifecycle-events.md). Machine-readable spec: [asyncapi.yaml](../contracts/asyncapi.yaml).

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
| `dlq.<consumer-group>` | any record that failed in that group **because of the record** (§5) | original key | 1 | 14 d | delete | 2 (`dlq.telemetry-ingest` implemented, H4) |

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
| telemetry-worker | robot.lifecycle.v1, dlq.telemetry-ingest | same. **`dlq.telemetry-ingest` implemented** (H4, `rejected_messages.py`): classic `Producer`, `acks=all`, idempotence on, `linger.ms=0`, `message.timeout.ms=5000`, original key; the worker waits for each delivery report before committing the record's offset. `robot.lifecycle.v1`: Proposed (H6) |
| backend modules (P4) | mission/control/incident topics | **only through the transactional outbox relay** |

| Consumer group | Service | Topics | Commit | Idempotency |
|---|---|---|---|---|
| `telemetry-ingest` | telemetry-worker | robot.telemetry.v1 | after Mongo + Redis writes, or after the DLQ delivery report (H4) | Redis `SET NX dedupe:v1:{robot_id}:{event_id}` (H3) + `(boot_epoch, sequence)` guard (ADR-0018) |
| `fleet-lifecycle` | backend fleet | robot.lifecycle.v1 | after the Postgres tx | PK on `event_id` |
| `realtime-{instance}` | backend realtime | telemetry + lifecycle | none (starts at latest; ephemeral) | n/a (latest-wins conflation) |
| `incident-engine` (P4) | backend incident | lifecycle, alerts | after the tx | `processed_events` |
| `analytics` (P4+) | analytics svc | missions, commands, incidents | after the write | upsert by `event_id` |

**Why `realtime` uses a group per instance:** in a shared consumer group, each backend instance would get only *some* partitions and therefore only some robots. Clients connected to that instance would miss the others. A unique group per instance gives broadcast semantics. Its cost is that every instance reads the full topic (fine for N ≤ a few instances; beyond that, add a downsampled `robot.state` topic).

## 5. Failures, retries and the DLQ

> **Status: Implemented for the telemetry worker** (Phase 2 step H4, 2026-12-22; `dlq.telemetry-ingest`, [worker README](../../apps/telemetry-worker/README.md)). **Changed from the first design (decision D4, ADR-0006 amendment):** retries exhausted on an outage **halt** the worker (exit 1, nothing committed past the failure) instead of going to the DLQ. The DLQ is only for errors caused by the record. Pause/resume, retry topics and the replay CLI (H8) are still Proposed.

```mermaid
flowchart TD
  R[record] --> P{process}
  P -- ok --> CM[commit]
  P -- "unknown event type" --> CM
  P -- "non-retryable, caused by the record<br/>invalid (undecodable · not an object · unknown MAJOR · schema · non-finite · aggregate_id ≠ robot_id · oversize · BSON)<br/>or refused for good by a store (Mongo codes 2/121/10334 · Redis WRONGTYPE)" --> DLQ["produce to dlq.{group}, acks=all, zstd<br/>original key, value bytes and headers<br/>(a stub if too large for the DLQ)<br/>+ error.class, error.message, original.topic/partition/offset, failed_at, consumer.group"]
  DLQ -- "delivery report OK" --> CM
  DLQ -- "delivery fails" --> B
  P -- "retryable, caused by the environment<br/>Redis / Mongo unreachable · timeout · READONLY · OOM · BUSY · LOADING · MASTERDOWN · CLUSTERDOWN · TRYAGAIN" --> B{"attempt < 8?"}
  P -- "a store refuses every record<br/>Redis NOPERM · Lua runtime error · NOSCRIPT · unknown code<br/>Mongo authentication / rights" --> F["halt: exit 1 at once, offset NOT committed"]
  B -- yes --> W["sleep backoff<br/>200 ms × 2^n + up to 50 % jitter, cap 5 s"] --> P
  B -- no --> H["halt: exit 1, offset NOT committed<br/>(the restarted pod resumes there; never the DLQ)"]
```

- **Why an outage never goes to the DLQ (D4):** it is not the record's fault. Sending every record to the DLQ during a Redis or MongoDB outage would empty the stream into it and break the per-robot order. Halting keeps the offsets uncommitted, and the restarted worker resumes from them.
- **Only the record's own fault goes to the DLQ (security review S1):** an error that would refuse EVERY record (missing Redis rights `NOPERM`, a Lua runtime error, an unknown error code) halts the worker at once (exit 1) instead, or a broken environment would drain the stream into the DLQ. Of the Redis replies, only `WRONGTYPE` (the script's own type checks on this robot's keys) and a reply outside the script's protocol are dead-lettered. Residual risk, documented only: MongoDB code 121 (document failed validation) is dead-lettered as record-caused; if an operator adds a broken `$jsonSchema` validator to `telemetry.samples`, every record would be refused with 121 and drain into the DLQ (`records_dlq` climbing is the signal; replay with H8 after the fix).
- **A letter too large for the DLQ goes as a stub (security review S2):** the consumer's size limit is on the FETCHED bytes, which can be compressed, so an input record of a few KB on the wire can decompress to megabytes. Copied as is, it would be refused (MSG_SIZE_TOO_LARGE) on every retry and halt the worker on every restart. When key + value + headers exceed about 1.08 MB, or the client or broker refuses the letter for its size, the worker sends a stub instead (no value, no original headers, `original.truncated`, `original.value.bytes`; see `DeadLetter` in asyncapi.yaml). The original bytes then stay only in the input topic, until its 24 h retention ends.
- **The DLQ is capped:** 14 days AND 512 MiB (`retention.bytes`, 64 MiB segments). Trade-off: a flood of bad records deletes the oldest letters before 14 days, instead of filling Kafka's disk (the 4Gi volume in Helm). Letters are zstd-compressed.
- **Commit invariant:** an offset is committed only when every side effect of its record is durable: its document stored and its live write done, **or** its DLQ delivery confirmed. A DLQ produce that keeps failing is retried like an outage, then halts **without** committing that offset.
- **No dedupe mark for a dead-lettered record:** the mark means "document stored and live write done". A replay of the DLQ record after a fix (H8) is then processed once, and a second replay is a duplicate.
- **At-least-once into the DLQ too:** a record dead-lettered but not yet committed (crash, halt, stop) is dead-lettered again after the restart. DLQ readers dedupe on `original.topic`/`original.partition`/`original.offset`.
- **The header contract** is in [asyncapi.yaml](../contracts/asyncapi.yaml) (`DeadLetter`) and checked by a unit test. The DLQ values are not schema-validated, on purpose: they are the bad records. `error.message` is the worker's own reason (never the payload, never a server reply, never a parser's text that could repeat an input value), at most 512 printable ASCII characters. Original headers named like a DLQ header are dropped, so they cannot be planted. Original headers the consumer cannot read (a name that is not UTF-8) are dropped too, with `original.headers.dropped=true`, instead of crashing the poll loop.
- Retries **block the partition** they happen on. That's acceptable because retryable errors usually hit every partition at once (the DB is down). The total backoff stays well under `max.poll.interval.ms`.
- **Pause/resume** is used for sustained downstream slowness (backpressure) instead of piling up retries.
- **Retry topics** (non-blocking retries) are not added until blocking retries become a measured problem.
- **DLQ replay (Phase 2, H8, Proposed):** a CLI script re-publishes selected DLQ records to the original topic after a fix, keeping their original `event_id`. Idempotency makes the replay safe.
- **Poison message test (implemented, Testcontainers):** each invalid contract fixture of the handled event types lands in the DLQ with all headers and its exact bytes, and the next valid record on the same partition is applied and committed; a `WRONGTYPE` key gives a DLQ record, not a halt; a DLQ that cannot be written halts without committing the poisoned offset; the worker keeps going after 1,000 poison records; a gzip record that decompresses to 3 MB goes as a stub, and the next record is applied.

## 6. Flow: disconnection and recovery

> **Status:** the Redis half is **Implemented** (Phase 2 step H5, 2026-12-23, [ADR-0022](adr/0022-liveness-monitor-and-lifecycle-events.md)): STALE at 3 s and OFFLINE at 10 s of event time, ONLINE again on the next heartbeat, tested with the simulator's own `network_drop` events (Testcontainers). The `robot.disconnected` / `robot.connected` events, the lifecycle rows and the realtime push in the diagram are still **Proposed** (H6, H7; the realtime fan-out is Phase 3). Times in the diagram are illustrative: the simulator's last heartbeat before its drop is at 59.0 s.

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

**Event-time watermark:** the monitor compares each robot's last heartbeat with the **newest `occurred_at` this worker instance has processed** (one value for all the partitions it owns), not with the wall clock. It judges only robots it consumed from partitions it still owns. If the worker was down for 5 minutes, the backlog replays and no robot looks stale, because its heartbeats arrive in the same stream.
- **Lag gate (implemented, H5):** no judgement until every owned partition is read to its high watermark (from the consumer's `position` and its cached watermarks), armed again on every assignment and on a newer boot epoch, and required on every round. Read one partition at a time, a backlog would race the global watermark ahead of the other partitions.
- **Boot epoch (implemented, H5):** a restarted simulator replays its clock from 2026-01-01 ([ADR-0018](adr/0018-producer-boot-epoch.md)), so a record with a newer boot epoch resets the watermark to its event time; records of an older epoch never move it.
- **Edge case:** if *every* robot goes silent (every robot this instance consumes; the watermark is global per instance), the watermark stops advancing. To handle that, a wall-clock fallback is applied once consumer lag is about 0, since only then is the stream known to be current: the monotonic time since the watermark last advanced is added to it (`LIVENESS_FALLBACK_AFTER_S`). Time the worker spends not reading (a store backoff, a slow batch) never counts: it is a stall, which closes the gate until the next caught-up poll. This is detailed in [ADR-0012](adr/0012-reliability-baseline.md) and ADR-0022.
- **Simplification:** to keep things simple, the watermark is global per worker instance in the MVP, not per partition. This is safe with one instance (the worker Deployment uses `strategy: Recreate`); per-partition watermarks come before running multiple instances (ADR-0022).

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
| DLQ + backoff | Poison messages (DLQ) and transient failures (backoff, then halt: D4) | Drop / crash loop | DLQ monitoring + replay tooling | 2 (telemetry: implemented, H4) |
| Backpressure (pause/resume) | Slow Mongo must not crash the worker | Unbounded buffering (OOM) | Lag grows (visible) | 2 |
| Transactional outbox | Dual write (DB + Kafka) for business events | Publish after commit (can lose events); CDC/Debezium (more infra) | Relay process + outbox table cleanup | 4 |
| Saga (orchestrated) | Mission assignment spanning Mission + Control + robot ack | 2PC (not available across Kafka/robots) | Compensation logic | 4–5 |
| CQRS read models | Live state and analytics need shapes different from the write model | Query write DB directly | Eventual consistency, rebuild jobs | 1 (live), 4+ |
| Correlation IDs / tracing | Following one flow across services | Log grepping | Context propagation everywhere | 1 / 8 |

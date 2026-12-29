# Data Architecture

> **Status:** Proposed (Phase 0), partly implemented: the `identity.users` and `fleet.robots` tables exist (P1-06, P1-07), the telemetry worker writes the Redis `live:v1` keys (P1-10), and the backend reads them read-only (P1-11). The MongoDB `telemetry` history store and its writer user exist (Phase 2 step H1, 2026-12-17), and the worker writes every valid event to it in batches before it commits (step H2, 2026-12-17). The `control.commands` and `mission.missions` tables exist (ADR-0026, 2026-12-28). Last updated 2026-12-29. Decision record: [ADR-0007](adr/0007-data-ownership-and-stores.md).

## 1. Ownership: one writer per store

| Store / namespace | Owner (only writer) | Readers | Contents | Lifecycle |
|---|---|---|---|---|
| Postgres schema `identity` | backend `auth` module | — | users, roles, password hashes | durable |
| Postgres schema `fleet` | backend `fleet` module | — | robots (**implemented**, P1-07); sites, `robot_lifecycle_events`, `processed_events` (proposed) | durable |
| Postgres schema `control` | backend `control` module | — | `commands` (**implemented**, [ADR-0026](adr/0026-robot-command-channel.md)): every command sent to a robot, who asked, when, and the result. Taking and releasing manual control are commands, with their `session_id`; the motion orders are never stored, and who drives is kept in the backend's memory ([ADR-0027](adr/0027-manual-driving.md)) | durable; retained ≥ 1 year (proposed) |
| Postgres schema `mission` | backend `mission` module | — | `missions` (**implemented**, [ADR-0026](adr/0026-robot-command-channel.md)): who asked, target, state, times. A partial unique index allows one active mission per robot | durable; retained ≥ 1 year (proposed) |
| Postgres `incident`, `outbox` (P4) | owning module | — | incidents, outbox | durable; audit retained ≥ 1 year (proposed) |
| MongoDB db `telemetry` (P2) | telemetry-worker, as `telemetry_writer` (custom role `telemetry_samples_writer`: `insert` on `telemetry.samples` only). Created by its setup command `robofleet-telemetry-worker-db` (**implemented**, H1); the batched samples writes (**implemented**, H2) | analytics (read-only user, P4+) | time-series `samples` (**implemented**, written since H2); `diagnostics` documents (proposed) | TTL 30 days on `ingested_at` (`TELEMETRY_HISTORY_TTL_S`, implemented) |
| Postgres schema `fleet_agent` | fleet agent's `robofleet-fleet-agent-db` (migrations, seed) | fleet agent (`fleet_agent_reader`: SELECT on `maintenance_event` only) | FICTIONAL maintenance events | durable (demo data) |
| Local directory `FLEET_AGENT_MEMORY_DIR` (default `.fleet-agent-memory/`, gitignored) | fleet agent (Strands `SnapshotSessionManager` on `LocalFileStorage`, ADR-0019) | fleet agent only | one JSON conversation snapshot per user (hash of the JWT `sub`) | never purged automatically; delete the directory to forget |
| MongoDB db `fleet_agent` | fleet agent's `robofleet-fleet-agent-mongo-db` (seed only) | MongoDB MCP server as `fleet_agent_mcp_reader` (role `read` on this db only, ADR-0019) | FICTIONAL `incident_notes`, `shift_reports` | durable (demo data) |
| Redis `live:*` | telemetry-worker | backend `live-state` (read-only, **documented exception**) | latest state, last-seen index | ephemeral; rebuildable |
| Redis `dedupe:*` | telemetry-worker (**implemented**, Phase 2 step H3) | — | processed `event_id`s | TTL 15 min (`TELEMETRY_DEDUPE_TTL_S`, 300–3600 s) |
| Redis `rt:*`, `rl:*` (proposed) | backend | — | socket adapter, rate limits | ephemeral |

**Rules:**
- No service connects to another service's database.
- Starting in Phase 5, each service gets its own DB user with grants only on its own schema.
- Redis is **never** authoritative for business or safety state.

### The Redis read-model exception

The backend needs the latest state of every robot for `GET /robots/live` and for the WebSocket initial snapshot. Instead of building a second projection, it reads the worker's `live:*` keys **read-only**, through a versioned key contract (below).

**Switch criteria:** the backend builds its own projection from `robot.telemetry.v1` once any of these happens:
- the worker and the backend are owned or deployed by different teams;
- the key contract changes more than once per phase;
- the backend needs a derived field the worker doesn't produce.

## 2. Schemas

### PostgreSQL (Prisma, Phase 1)

`USER` (`identity`) and `ROBOT` (`fleet`) are **implemented** (P1-06, P1-07): `apps/backend/prisma/schema.prisma` is the source of truth. `SITE` and `ROBOT_LIFECYCLE_EVENT` are **proposed**.

```mermaid
erDiagram
  SITE |o..o{ ROBOT : "hosts (Proposed, no FK yet)"
  ROBOT ||--o{ ROBOT_LIFECYCLE_EVENT : has
  USER }o--|| ROLE : has
  SITE {
    text site_id PK "Proposed"
    text name
  }
  ROBOT {
    text robot_id PK "rbt- + lower(serial_number)"
    text serial_number UK "case kept"
    text model
    text site_id "plain text, no FK (Phase 1)"
    Capability_array capabilities "enum array"
    text firmware_version "nullable"
    text software_version "nullable"
    LifecycleState lifecycle_state "ACTIVE at registration"
    timestamptz registered_at
  }
  ROBOT_LIFECYCLE_EVENT {
    uuid event_id PK "idempotency key"
    text robot_id FK
    text event_type
    timestamptz occurred_at
    jsonb payload
  }
  USER {
    uuid user_id PK
    text email UK
    text password_hash "argon2id"
    text role FK
  }
  ROLE {
    text role PK
  }
```

**ROBOT (implemented, P1-07):**
- **`robot_id` is derived from the serial:** `robot_id = 'rbt-' + lower(serial_number)`, so `SIM-AMR-0001` gets `rbt-sim-amr-0001`.
  - Reason: the simulator scenario (`robotics/python-simulator/scenarios/warehouse-1.yaml`) and its golden determinism hash already use `rbt-sim-amr-000N` for serial `SIM-AMR-000N`. The registry must produce the same id.
  - Consequence: `serial_number` is limited to `^[A-Za-z0-9-]{1,40}$` (openapi `RegisterRobotRequest`), so every derived id matches `^rbt-[a-z0-9-]{1,40}$`.
  - Two serials that differ only by case derive the same `robot_id`. The second registration is a 409, because the stored serial is compared exactly.
- **Registration is idempotent by `robot_id`.** The same attributes give 200 with the stored robot. Different attributes give 409. Capabilities are compared as a set. A concurrent duplicate insert hits the primary key or the unique serial; the backend re-reads and compares, and never answers 500.
- **`site_id` has no foreign key in Phase 1.** It is plain text, and no `sites` table exists yet. *Proposed:* a `fleet.sites` table and the FK, when a story needs site metadata (name, map).
- `capabilities` is a PostgreSQL enum array (`fleet."Capability"[]`), so the database rejects unknown values too. Adding a capability is a contract change (openapi first), then a migration.

`robot_lifecycle_events.event_id` is the primary key, so an insert that conflicts on it is a no-op. That makes the lifecycle consumer idempotent without a separate `processed_events` table. The generic `processed_events(consumer, event_id)` table is added when a consumer's side effects don't create their own row.

### MongoDB time-series (Phase 2)

**The store is implemented (step H1, 2026-12-17)** by the worker's one-off setup command `robofleet-telemetry-worker-db` (`services/telemetry-worker/src/robofleet_telemetry_worker/mongo_setup.py`), run as a MongoDB administrator: by hand against compose, as the Helm hook Job `telemetry-mongo-db` (weight 40) in the cluster. The running worker never needs admin rights. What it creates, idempotently:

```js
// database `telemetry` (same mongod as `fleet_agent`: two databases, two owners)
db.createCollection("samples", {
  timeseries: { timeField: "ingested_at", metaField: "meta", granularity: "seconds" },
  expireAfterSeconds: 2592000 // 30 days, TELEMETRY_HISTORY_TTL_S
});
// a robot's history by event time; NOT unique (time-series collections do not support it)
db.samples.createIndex({ "meta.robot_id": 1, occurred_at: -1 }, { name: "meta_robot_id_occurred_at" });
// MongoDB 6.3+ also adds { meta: 1, ingested_at: 1 } by itself on a new time-series collection.
// then the role, then the user: the writer never exists before the time-series collection
db.createRole({ role: "telemetry_samples_writer", roles: [],
                privileges: [{ resource: { db: "telemetry", collection: "samples" }, actions: ["insert"] }] });
db.createUser({ user: "telemetry_writer", pwd: <TELEMETRY_MONGO_WRITER_PASSWORD>,
                roles: [{ role: "telemetry_samples_writer", db: "telemetry" }], mechanisms: ["SCRAM-SHA-256"] });
```

- **Time field `ingested_at`, not `occurred_at`** (decision D3 of the [Phase 2 plan](../roadmap/phase-2-plan.md)). A time-series TTL counts from the time field. The simulator's clock starts on 2026-01-01, so a TTL on the event time would delete every simulated document within a minute. `ingested_at` is the worker's wall clock at insert; `occurred_at` stays a normal, indexed field. Cost: range queries on event time cannot use bucket pruning (fine at 15 events/s).
- **Re-runs:** an existing `samples` keeps its data; only its TTL is realigned (`collMod`, which takes no other option for a time-series collection). A collection of another shape (not time-series, another `timeField`, `metaField` or `granularity`) cannot be converted in place, so the command stops (exit 1) without touching it. The role's privileges and the writer's password and roles are reset on every run, from the environment (in the cluster, the Secret key `telemetry-mongo-writer-password`).
- **Document shape (implemented in H2, `domain.history_document`):** `{ ingested_at, occurred_at, event_id, event_type, meta: { robot_id, schema_version }, sequence, boot_epoch, ...measurements }`. `ingested_at` (the time field) is the worker's clock; `occurred_at` is a BSON date too, so the `{ meta.robot_id, occurred_at }` index serves a robot's history by event time. The telemetry measurements are top-level fields with fixed names (`x_m, y_m, yaw_rad, linear_x_mps, angular_z_radps, acceleration_mps2, battery_percentage, charging, battery_voltage_v, temperature_c, cpu_percent, memory_percent, network_latency_ms, link_quality_percent, transport, operational_status, mission_id, mission_progress_percent`, `null` = unknown) plus the arrays `motors`, `joint_states`, `error_codes`, `sensor_faults`; no key is ever taken from the payload. Heartbeats are stored too, with no measurements, so the history shows gaps. **Deviations from the proposed shape:** no `meta.site_id` (neither the telemetry envelope nor its payload carries one; it would need a contract change), and `sequence` and `boot_epoch` are added (they tell a duplicate from a gap).
- **Least privilege (after the H1 security review):** `telemetry_writer` has one custom role, `telemetry_samples_writer`, whose only privilege is `insert` on `telemetry.samples`. No `find`: H2 only inserts, and dedupe (H3) is in Redis. Testcontainers-tested on `mongo:8.0.40`:
  - `insert_many` into the time-series collection works with that privilege alone; the buckets collection `system.buckets.samples` needs no privilege of its own;
  - `find`, `update_one`, `delete_many`, `drop`, `create_index`, `create_collection` and an insert into another `telemetry` collection all get code 13 "unauthorized", as does any read or write on another database (`fleet_agent`, `admin`, any other).
- **Measured limit: implicit creation.** The `insert` action alone lets an insert into a **missing** `samples` create it implicitly, as a plain collection with no TTL; no privilege can forbid that. Two guards: the setup command creates the collection, then the role, then the user, so on a fresh store the writer never exists before the time-series collection; and if an administrator drops `samples` while the worker runs, the next setup run sees the plain collection and stops (exit 1). Both are Testcontainers-tested. **Decided in H2: the worker does not check the collection type at start.** The check needs `listCollections` on `telemetry`, which the insert-only writer does not have, and adding it would widen the role; the worker's start-up check is a `ping` that logs in (a wrong password or user fails there, exit 1). The setup command remains the only shape check.
- **Isolation is by database and user, not by process:** one mongod serves both owners. A noisy telemetry writer can slow the fleet agent's reads. Accepted on a laptop; noted for Phase 8.

Verified against the MongoDB manual (time-series automatic removal, `collMod`, secondary-index limitations, built-in roles) and the installed pymongo 4.20.3 (`Database.create_collection` forwards `timeseries` and `expireAfterSeconds`):

- unique indexes are **not** supported on time-series collections, so dedup happens in Redis (H3);
- secondary indexes on a `metaField` subfield and on a measurement field (`occurred_at`) are supported.

**Writes (step H2, implemented 2026-12-17)** are batched with `insert_many(ordered=False)`. The poll batch is the write batch: `consume(num_messages=500, timeout=0.2)` returns 500 records or what came within 200 ms, whichever comes first (`TELEMETRY_BATCH_MAX_RECORDS`, `TELEMETRY_BATCH_MAX_WAIT_MS`; tunable in the Phase 8 benchmarks). There is no second buffer and no timer. The client is PyMongo's `AsyncMongoClient` with 5 s timeouts, no driver retry, and write concern `j: true` (a document counts only once it is journaled). Per batch: validate, insert, then the Redis live writes, then the offsets become pending. **Commit invariant:** an offset is committed only when its document is stored and its live write is done; a record whose document was stored but whose live write did not happen (stop, deadline rewind, halt, lost partition) is redelivered and stored again: a duplicate, never a gap. Since dedupe (H3, below), a replayed record already marked done is dropped before the insert. Errors: connection errors and timeouts are retried with the worker's bounded backoff, then the worker halts (D4, never the DLQ); a partial bulk failure retries only the failed documents, and any per-document code is retryable except the permanent ones (2 `BadValue`, 121 `DocumentValidationFailure`, 10334 `BSONObjectTooLarge`); a document rejected for good sends its record to the DLQ (`history_document_rejected`, step H4, no live write; until H4 it halted the worker with exit 3); a refused login exits 1. Before the insert, a record value or encoded document above `TELEMETRY_MAX_RECORD_BYTES` (64 KiB), or a document BSON cannot encode, makes the record invalid (sent to the DLQ since H4), so one record can never fail the whole batch's insert.

### Redis key contract `live:v1` (Phase 1)

| Key | Type | Fields / members | Writer |
|---|---|---|---|
| `live:v1:robot:{robot_id}` | HASH | `connectivity, operational_status, x_m, y_m, yaw_rad, battery_percentage, charging, temperature_c, mission_id, mission_progress_percent, last_seen_at, last_sequence, last_boot_epoch, updated_at` | worker (**implemented**, P1-10; `connectivity` STALE/OFFLINE by its liveness monitor since Phase 2 step H5); read-only reader: backend live-state module (**implemented**, P1-11) |
| `live:v1:last_seen` | ZSET | member = robot_id, score = last heartbeat `occurred_at` (epoch ms), only ever raised (`ZADD GT`) within one producer boot epoch; a newer boot epoch drops the old score (ADR-0018) | worker (**implemented**, P1-10) |
| `dedupe:v1:{robot_id}:{event_id}` (event_id lower-cased) | STRING (`SET NX EX`, default 900 s) | the event's digest: 32 hex characters of SHA-256 over (robot_id, boot_epoch, sequence, occurred_at) | worker (**implemented**, Phase 2 step H3, 2026-12-22), set by the live-update script itself |

The key prefix carries a version (`v1`). A breaking change writes `v2` keys in parallel until all readers have migrated.

**Writer (Implemented in P1-10, [`services/telemetry-worker`](../../services/telemetry-worker/README.md)).** Each update is one Lua script. It checks the key types first, so a wrong type fails before any write. Then, only when the incoming pair `(boot_epoch, sequence)` is greater than the stored `(last_boot_epoch, last_sequence)` (compared lexicographically, each part byte by byte as a decimal string; a missing epoch is `0`), it updates `live:v1:last_seen` and runs `HSET` (`last_sequence` and `last_boot_epoch` come from the compared values themselves), then `HDEL`, all atomically. A newer boot epoch (the producer restarted, its sequence is back at 0) wins at once; an older one (a replay from before the restart) is refused ([ADR-0018](adr/0018-producer-boot-epoch.md), implemented 2026-12-14). The rules:

- a `null` event value deletes the field;
- a field the event leaves out keeps its value (a heartbeat never erases the pose);
- `connectivity` becomes `ONLINE` on a heartbeat.

**Liveness (Implemented in Phase 2 step H5, 2026-12-23, [ADR-0022](adr/0022-liveness-monitor-and-lifecycle-events.md)).** The same worker process moves a silent robot's `connectivity` forward to `STALE` (3 s) then `OFFLINE` (10 s), judged on **event time**: its age is the worker's watermark (the newest `occurred_at` it processed, reset by a newer producer boot epoch) minus the robot's `live:v1:last_seen` score. After each complete batch, once the consumer is caught up (lag gate), it reads `ZRANGEBYSCORE live:v1:last_seen -inf <watermark - 3 s>` and runs a second Lua script per robot to move: a compare-and-set that changes `connectivity` (and `updated_at`) only if the robot's score is still the one judged, so a heartbeat applied meanwhile wins, and only forward (never OFFLINE back to STALE; never a new hash). A heartbeat sets `ONLINE` again. It judges only robots consumed from partitions it owns, and the worker Deployment uses `strategy: Recreate`, so one instance judges at a time. The worker is still the single writer of `live:v1` (ADR-0007). Lifecycle events on `robot.lifecycle.v1` are step H6, proposed.

**Dedupe (Implemented in Phase 2 step H3, 2026-12-22).** Before the history insert, one pipelined `GET dedupe:v1:{robot_id}:{event_id}` per distinct mark of the batch drops the events already done: a record is a duplicate only when its digest equals the stored one (a different digest is an **id collision**: logged with topic, partition and offset only, counted as `records_id_collision`, and the record is processed normally; the mark keeps its first writer). A wrong-type key answers `WRONGTYPE` for that key alone and reads as "not done", so the script below refuses the record (sent to the DLQ since step H4). `EXISTS` was not used: it is 1 for a key of any type and would silently drop the record. Within one batch, a later copy with the same digest is a duplicate too (the first copy wins); with another digest it is a collision. **Scope (security review S1):** the key carries the robot id and the value the digest, so a producer reusing an event id of another robot gets another key, and one reusing an id of the same robot with other content is processed, not dropped. After the MongoDB flush, the same Lua live-update script also runs `SET dedupe:v1:{robot_id}:{event_id} <digest> NX EX <TTL>` on every verdict, the refused `stale` and `old_epoch` ones included (their document was written), after its key-type checks (the mark must be a string or absent) and atomically with the live write. **Marked last on purpose:** a mark set before the insert, followed by a crash, would make the redelivery a "duplicate" and lose its document; marking last leaves one duplicate document at worst (a crash, stop, halt or lost partition between the insert and the script), which ADR-0006 accepts. Other residual duplicates: a replay later than the TTL, and any replay after a Redis restart (no persistence, ADR-0007). A dropped record is counted as `records_duplicate` (stop log and the 60 s `worker stats` log line). A full Redis (`maxmemory 128mb`, `noeviction`) answers `OOM`, which stays retryable (then a halt): events are never dropped for lack of memory. Sizing: one mark measured at about 185 bytes (growth of `used_memory` over 10,000 marks with their digest and TTL, `redis:8.12.0-alpine`; `MEMORY USAGE` reports 123), so 900 s at 15 events/s (13,500 keys) is about 2.5 MB; at the L2 target (10k events/s) it would be about 9 M keys and would not fit (a Phase 8 note).

Still proposed for Phase 2: TTLs on the live keys. STALE and OFFLINE are implemented (step H5, above). The producer sequence-reset fix (backlog P2-09) is done (ADR-0018).

**Reader (Implemented in P1-11, [`apps/backend` live-state module](../../apps/backend/README.md)).** The backend only runs `HGETALL` on these keys (checked with `INFO commandstats` in its Testcontainers test). It validates every hash against `live.v1` and treats a hash that fails, or a key of another type, as unknown for that robot only (`connectivity: UNKNOWN`, a warning in the logs). The fleet registry, not Redis, decides which robots are listed. It does not read `live:v1:last_seen`. **When the worker is stopped** (Implemented 2026-12-29), nobody moves a robot from `ONLINE` to `STALE` in Redis, so the backend does it in its answer: a stored `ONLINE` whose `updated_at` (the worker's wall clock) is more than 10 s older than the backend's clock is returned as `STALE`, and a new mission for that robot is refused. The hash is not changed, and the other stored values of `connectivity` are returned as they are. `last_seen_at` is simulated time and is never compared with the wall clock.

**Hash encoding (Implemented as a contract in P1-04).** The hash is contract-tested in both languages: [`read-models/live.v1.schema.json`](../../packages/event-contracts/schemas/read-models/live.v1.schema.json) describes the `HGETALL` result, with golden fixtures, a generated TS type and a generated Pydantic model. Redis hashes hold only strings and cannot hold `null`, so:

| Value | Encoding |
|---|---|
| number | decimal string, e.g. `"12.4"`, `"-1.2e-05"` (never `NaN` or `inf`) |
| integer (`last_sequence`, `last_boot_epoch`) | non-negative decimal string, e.g. `"1842"`. `last_boot_epoch` is absent in hashes written before ADR-0018 (read as `"0"`) |
| boolean (`charging`) | `"true"` or `"false"` |
| timestamp | RFC 3339 UTC string, same pattern as the events |
| enum | the event enum value, e.g. `"ONLINE"` |
| unknown or faulted | **field absent** (the worker `HDEL`s it). Never an empty string |

Required on every hash: `last_sequence`, `last_seen_at`, `updated_at`. `mission_progress` was renamed `mission_progress_percent` (unit suffix rule) before anything wrote it.

## 3. Telemetry pipeline

```mermaid
flowchart LR
  SIM[simulator] -- "envelope JSON, key=robot_id" --> T[(robot.telemetry.v1)]
  T --> C{{"telemetry-worker<br/>consumer group telemetry-ingest"}}
  C --> V{validate<br/>schema + MAJOR}
  V -- "invalid (H4)" --> DLQ[(dlq.telemetry-ingest)]
  V -- valid --> B["poll batch = write batch<br/>500 records / 200 ms"]
  B -- "1. pipelined GET dedupe:v1:{robot_id}:{event_id}" --> D{"same digest stored,<br/>or an identical copy in the batch?"}
  D -- duplicate --> SKIP[skip, records_duplicate]
  D -- new --> MG[(Mongo samples)]
  MG -- "2. insert_many(ordered=False)" --> LS["3. per record, after the insert: one Lua script<br/>update live:v1 hash + last_seen ZSET<br/>(only if (boot_epoch, sequence) > stored pair)<br/>+ SET NX EX dedupe:v1:{robot_id}:{event_id} = digest (every verdict)"]
  LS --> RD[(Redis)]
  MG -. "document rejected for good (H4)" .-> DLQ
  LS -. "write rejected for good, e.g. WRONGTYPE (H4)" .-> DLQ
  LM["liveness monitor (H5)<br/>event-time watermark, lag gate"] -- "ZRANGEBYSCORE last_seen,<br/>compare-and-set STALE/OFFLINE" --> RD
  LM -. "lifecycle events (H6, proposed)" .-> L[(robot.lifecycle.v1)]
  B -. "after Mongo + Redis succeed,<br/>or after the DLQ delivery report" .-> CO[commit offsets]
```

**Ordering safeguard:** the live state is updated only when `(payload.boot_epoch, payload.sequence)` is greater than the stored `(last_boot_epoch, last_sequence)`. That way a redelivered or out-of-order sample can never roll the state back, and a restarted producer (newer boot epoch, sequence back at 0) is followed at once. **Implemented** in P1-10 (atomic Lua script; Testcontainers-tested), with the boot epoch since 2026-12-14 (ADR-0018). In the diagram, the validation, the dedupe pre-check and mark (H3), the Mongo batch (H2), the live update, the DLQ (H4: invalid records and writes a store refuses for good, with no dedupe mark) and the commit after both writes or after the DLQ delivery report exist so far, and so does the liveness monitor's STALE/OFFLINE write (H5, ADR-0022). Its lifecycle events (H6) are still proposed.

**Backpressure:** when Mongo writes slow down and the buffer passes its high-water mark, the worker **pauses** its assigned partitions and resumes below the low-water mark. Kafka then absorbs the backlog, and lag becomes the visible signal.

## 4. Consistency model

| Data | Consistency | Why acceptable |
|---|---|---|
| Robot registry, missions, leases | Strong (single Postgres transaction) | Business invariants: one active lease, valid transitions |
| Live state | Eventual (~100 ms to a few s) | Display only; never used for safety decisions |
| Telemetry history | Eventual; rare duplicates are possible after a crash | Analytics tolerate them, and they are documented |
| Lifecycle history in Postgres | Eventual (Kafka → consumer) and idempotent | Audit and display |

## 5. Data lifecycle

| Data | Retention (proposed) | Mechanism |
|---|---|---|
| Kafka `robot.telemetry.v1` | 24 h | `retention.ms` |
| Kafka lifecycle / alerts / incidents / missions / commands | 7 / 14 / 30 / 30 / 30 days | `retention.ms` |
| Mongo telemetry samples | 30 days (implemented in H1, configurable) | Time-series TTL (`expireAfterSeconds`) on `ingested_at`, `TELEMETRY_HISTORY_TTL_S` |
| Aggregates (Phase 4+) | 1 year | Analytics store (to decide: Postgres rollup tables or Mongo `$merge`) |
| Postgres audit (commands, sessions, incidents) | ≥ 1 year | Partition by month (Phase 8) |
| Redis live and dedupe | Minutes | TTL and overwrite |

# Data Architecture

> **Status:** Proposed (Phase 0), partly implemented: the `identity.users` and `fleet.robots` tables exist (P1-06, P1-07), the telemetry worker writes the Redis `live:v1` keys (P1-10), and the backend reads them read-only (P1-11). MongoDB comes in Phase 2. Last updated 2026-12-09. Decision record: [ADR-0007](adr/0007-data-ownership-and-stores.md).

## 1. Ownership: one writer per store

| Store / namespace | Owner (only writer) | Readers | Contents | Lifecycle |
|---|---|---|---|---|
| Postgres schema `identity` | backend `auth` module | — | users, roles, password hashes | durable |
| Postgres schema `fleet` | backend `fleet` module | — | robots (**implemented**, P1-07); sites, `robot_lifecycle_events`, `processed_events` (proposed) | durable |
| Postgres `mission`, `control`, `incident`, `outbox` (P4) | owning module | — | missions, sessions, commands, incidents, outbox | durable; audit retained ≥ 1 year (proposed) |
| MongoDB db `telemetry` (P2) | telemetry-worker | analytics (read-only user, P4+) | time-series `samples`, `diagnostics` documents | TTL 30 days (proposed) |
| Postgres schema `fleet_agent` | fleet agent's `robofleet-fleet-agent-db` (migrations, seed) | fleet agent (`fleet_agent_reader`: SELECT on `maintenance_event` only) | FICTIONAL maintenance events | durable (demo data) |
| Local directory `FLEET_AGENT_MEMORY_DIR` (default `.fleet-agent-memory/`, gitignored) | fleet agent (Strands `SnapshotSessionManager` on `LocalFileStorage`, ADR-0019) | fleet agent only | one JSON conversation snapshot per user (hash of the JWT `sub`) | never purged automatically; delete the directory to forget |
| MongoDB db `fleet_agent` | fleet agent's `robofleet-fleet-agent-mongo-db` (seed only) | MongoDB MCP server as `fleet_agent_mcp_reader` (role `read` on this db only, ADR-0019) | FICTIONAL `incident_notes`, `shift_reports` | durable (demo data) |
| Redis `live:*` | telemetry-worker | backend `live-state` (read-only, **documented exception**) | latest state, last-seen index | ephemeral; rebuildable |
| Redis `dedupe:*` | telemetry-worker | — | processed `event_id`s | TTL 15 min |
| Redis `rt:*`, `rl:*`, `lease:*` | backend | — | socket adapter, rate limits, lease TTL mirror | ephemeral |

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

```js
db.createCollection("samples", {
  timeseries: { timeField: "occurred_at", metaField: "meta", granularity: "seconds" },
  expireAfterSeconds: 2592000 // 30 days (proposed)
});
// meta = { robot_id, site_id, schema_version }; measurements flattened from the payload
// secondary index for per-robot range queries:
db.samples.createIndex({ "meta.robot_id": 1, occurred_at: -1 });
```

To verify in Phase 2 against the MongoDB docs:
- whether unique indexes are supported on time-series collections (assumed **no**, so dedup happens in Redis);
- granularity and bucketing options in the installed MongoDB version.

**Writes** are batched with `insert_many(ordered=False)`. A batch closes at 500 documents or 200 ms, whichever comes first (tunable in the Phase 8 benchmarks).

### Redis key contract `live:v1` (Phase 1)

| Key | Type | Fields / members | Writer |
|---|---|---|---|
| `live:v1:robot:{robot_id}` | HASH | `connectivity, operational_status, x_m, y_m, yaw_rad, battery_percentage, charging, temperature_c, mission_id, mission_progress_percent, last_seen_at, last_sequence, last_boot_epoch, updated_at` | worker (**implemented**, P1-10); read-only reader: backend live-state module (**implemented**, P1-11) |
| `live:v1:last_seen` | ZSET | member = robot_id, score = last heartbeat `occurred_at` (epoch ms), only ever raised (`ZADD GT`) within one producer boot epoch; a newer boot epoch drops the old score (ADR-0018) | worker (**implemented**, P1-10) |
| `dedupe:v1:{event_id}` | STRING (SET NX EX 900) | `1` | worker (proposed, Phase 2) |

The key prefix carries a version (`v1`). A breaking change writes `v2` keys in parallel until all readers have migrated.

**Writer (Implemented in P1-10, [`services/telemetry-worker`](../../services/telemetry-worker/README.md)).** Each update is one Lua script. It checks the key types first, so a wrong type fails before any write. Then, only when the incoming pair `(boot_epoch, sequence)` is greater than the stored `(last_boot_epoch, last_sequence)` (compared lexicographically, each part byte by byte as a decimal string; a missing epoch is `0`), it updates `live:v1:last_seen` and runs `HSET` (`last_sequence` and `last_boot_epoch` come from the compared values themselves), then `HDEL`, all atomically. A newer boot epoch (the producer restarted, its sequence is back at 0) wins at once; an older one (a replay from before the restart) is refused ([ADR-0018](adr/0018-producer-boot-epoch.md), implemented 2026-12-14). The rules:

- a `null` event value deletes the field;
- a field the event leaves out keeps its value (a heartbeat never erases the pose);
- `connectivity` becomes `ONLINE` on a heartbeat.

Still proposed for Phase 2: the dedupe key, TTLs on the live keys, STALE and OFFLINE. The producer sequence-reset fix (backlog P2-09) is done (ADR-0018).

**Reader (Implemented in P1-11, [`apps/backend` live-state module](../../apps/backend/README.md)).** The backend only runs `HGETALL` on these keys (checked with `INFO commandstats` in its Testcontainers test). It validates every hash against `live.v1` and treats a hash that fails, or a key of another type, as unknown for that robot only (`connectivity: UNKNOWN`, a warning in the logs). The fleet registry, not Redis, decides which robots are listed. It does not read `live:v1:last_seen`.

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
  V -- invalid --> DLQ[(dlq.telemetry-ingest)]
  V -- valid --> D{"dedupe<br/>SET NX event_id"}
  D -- duplicate --> SKIP[skip, count metric]
  D -- new --> B["batch buffer<br/>500 docs / 200 ms"]
  B --> MG[(Mongo samples)]
  D -- new --> LS["update live:v1 hash + last_seen ZSET<br/>(only if (boot_epoch, sequence) > stored pair)"]
  LS --> RD[(Redis)]
  LM["liveness monitor<br/>event-time watermark"] --> RD
  LM -- "ONLINE↔OFFLINE" --> L[(robot.lifecycle.v1)]
  B -. "after Mongo + Redis succeed" .-> CO[commit offsets]
```

**Ordering safeguard:** the live state is updated only when `(payload.boot_epoch, payload.sequence)` is greater than the stored `(last_boot_epoch, last_sequence)`. That way a redelivered or out-of-order sample can never roll the state back, and a restarted producer (newer boot epoch, sequence back at 0) is followed at once. **Implemented** in P1-10 (atomic Lua script; Testcontainers-tested), with the boot epoch since 2026-12-14 (ADR-0018). In the diagram, only the validation, the live update and the commit after the write exist so far. The DLQ, dedupe, Mongo batch and liveness monitor are Phase 2.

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
| Mongo telemetry samples | 30 days | TTL (`expireAfterSeconds`) |
| Aggregates (Phase 4+) | 1 year | Analytics store (to decide: Postgres rollup tables or Mongo `$merge`) |
| Postgres audit (commands, sessions, incidents) | ≥ 1 year | Partition by month (Phase 8) |
| Redis live and dedupe | Minutes | TTL and overwrite |

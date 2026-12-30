# Phase 2 Plan: Event hardening

> **File names (2026-12-30):** this plan keeps the names of its time. The worker's `application.py` was split since, and `domain.py`, `liveness.py`, `dlq_producer.py` and `shutdown.py` were renamed: see the [worker's layout](../../apps/telemetry-worker/README.md#layout).

> **Status: Proposed (2026-12-17); owner decisions the same day: cut B (H1 to H5), in this plan's order (D10).** **Steps H1 and H2 are implemented (2026-12-17), H3 and H4 (2026-12-22), and H5 (2026-12-23), see their sections; everything else is still Proposed.** No new dependency was installed (H1 added the already-locked `pymongo==4.20.3` to the worker). ADR changes so far: the ADR-0006 amendment (D4) was written in H4, and ADR-0022 (D5, D6) in H5, as Proposed, to be completed in H6; the ADR-0012 amendment (D8) is not written yet. The owner approved *starting* Phase 2; each step below still starts only after the owner approves it, and each step is its own pull request (ADR-0015).
> Scope source: [backlog](backlog.md) P2-01 to P2-08 (P2-09 is already done, [ADR-0018](../architecture/adr/0018-producer-boot-epoch.md)) and the [implementation roadmap](implementation-roadmap.md) Phase 2. Decisions it builds on: [ADR-0004](../architecture/adr/0004-kafka-topics-and-event-envelope.md), [ADR-0006](../architecture/adr/0006-at-least-once-idempotent-consumers.md), [ADR-0007](../architecture/adr/0007-data-ownership-and-stores.md), [ADR-0012](../architecture/adr/0012-reliability-baseline.md), [ADR-0013](../architecture/adr/0013-kafka-clients-and-broker.md), [ADR-0021](../architecture/adr/0021-local-kubernetes-deployment.md). Design references: [event-architecture.md](../architecture/event-architecture.md), [data-architecture.md](../architecture/data-architecture.md). Every step also plugs into the Kubernetes chart, following [kubernetes-plan.md Part 2](kubernetes-plan.md#phase-2-event-hardening).

## 1. Objective

Make the telemetry path survive bad messages, duplicates, slow stores and restarts, and make a silent robot visible.
- Telemetry history is kept in MongoDB, written in batches.
- A replayed event changes nothing.
- A poison record goes to a dead-letter topic (DLQ), and the next record is still processed.
- A robot that stops sending becomes **STALE**, then **OFFLINE**, measured on event time, and the change is published on `robot.lifecycle.v1`.
- The backend stores those lifecycle events once each and serves their history.

Kafka stays out of the motion-control loop. Every event in this phase is an observation (telemetry, liveness), never a command (ADR-0008).

**Exit criteria** (the roadmap's, made measurable). All are *targets* until a test that was actually run proves them.

| # | Criterion | How it is verified |
|---|---|---|
| E1 | N valid telemetry events in → N documents in `telemetry.samples` | Testcontainers (Kafka 4.4.0, Redis 8.12, MongoDB 8.0.40) |
| E2 | Replaying the same batch twice adds no live update and no history document (within the 15 min dedupe window); the dedupe counter goes up | Testcontainers |
| E3 | A poison record lands in `dlq.telemetry-ingest` with its error headers, and the next record on the same partition is processed | Testcontainers |
| E4 | A Redis or MongoDB outage is retried with bounded backoff, nothing is committed past the failure, and nothing reaches the DLQ because of it | Testcontainers (stop and restart the store container) |
| E5 | The `network_drop` scenario (robot 3, 30 s at t = 60 s) gives exactly **one** `robot.disconnected` and **one** `robot.connected` for robot 3, and nothing for the other robots | Integration test with the real simulator (`--duration-s 150 --real-time-factor 0`). The wall-clock fallback (H5) is set long in this test (for example 600 s), so it cannot fire when the fast run ends; the assertion covers the events produced while the stream flows. A separate unit test covers the fallback |
| E6 | Restarting the worker mid-run gives **zero** OFFLINE flaps and no duplicated lifecycle rows | Integration test (kill and restart the worker process), then a manual check in the kind cluster |
| E6b | Restarting the **simulator** mid-run (a new boot epoch, its clock back at 2026-01-01) gives no robot leaving ONLINE and **zero** lifecycle events | Integration test, then a manual check in kind (delete the simulator pod) |
| E7 | Duplicate lifecycle events give one row; `GET /api/v1/robots/{id}/lifecycle-events` matches [openapi.yaml](../contracts/openapi.yaml) | Backend Testcontainers + e2e |
| E8 | A DLQ record, replayed after a fix, keeps its `event_id` and is processed once | Testcontainers |

## 2. What exists today (checked in the code, 2026-12-17)

The telemetry worker (`apps/telemetry-worker`) already does more than its Phase 1 label says. Phase 2 builds on it rather than rewriting it.

| Already there | Where | What Phase 2 changes |
|---|---|---|
| `AIOConsumer`, manual commit **after** the Redis write, commit on revoke, drop on lost | `kafka_consumer.py`, `application.py` | The commit point must also wait for the Mongo flush and the DLQ delivery |
| Atomic Lua write with the `(boot_epoch, sequence)` guard: a replay can never roll the live state back | `redis_store.py` (ADR-0018) | Adds the dedupe key in the same script; liveness compare-and-set scripts |
| Error classes: invalid → logged and **skipped**; store unavailable → bounded backoff (8 attempts, cap 5 s), then **halt** (exit 1); anything else → **poison, halt** (exit 3) | `application.py`, `__main__.py` | Invalid and poison records go to the DLQ instead |
| Batch deadline (150 s) with rewind, under `max.poll.interval.ms` = 300 s | `application.py` | Kept. It already bounds memory (see step H9) |
| Heartbeat file + age-checking probes (readiness 30 s, liveness 240 s) | `health.py`, Helm `telemetry-worker/deployment.yaml` | The liveness budget must cover the Mongo backoff too |
| Graceful stop on SIGTERM: commit, close, exit 0 | `shutdown.py` | Must flush the Mongo batch first, inside the 30 s grace period |
| `live:v1:last_seen` ZSET (heartbeat event time in ms, per robot) | `redis_store.py` | The liveness monitor reads it |
| Lifecycle schemas `robot.connected`, `robot.disconnected`, `robot.status.changed` + fixtures | `packages/event-contracts` | Used as is; no schema change is planned for them |
| `ConnectivityState` enum `UNKNOWN, ONLINE, STALE, OFFLINE`; the dashboard already shows OFFLINE as critical and STALE as warning | `common.v1.schema.json`, `apps/dashboard/src/fleet/health.ts` | Nothing: the monitor only has to write the value |
| MongoDB 8.0.40 in compose (profile `infra`) and as a StatefulSet in the chart, used only by the fleet agent (db `fleet_agent`) | `compose.yaml`, `templates/mongo/` | Adds a second database, `telemetry`, with its own writer user |
| `pymongo==4.20.3` is already in `uv.lock` (the fleet agent uses it) | `apps/ai-agent/pyproject.toml` | The worker would depend on it too |

**What does not exist:** no `robot.lifecycle.v1` or DLQ topic, no Kafka producer in the worker, no Kafka client at all in the backend, no `robot_lifecycle_events` table.

**One trap found while reading:** the simulator's clock starts at `2026-01-01T08:00:00Z` (`warehouse-1.yaml`, `epoch`). A MongoDB time-series TTL counts from the document's *time field*. If that field is `occurred_at`, every simulated document is already about 11 months old and a 30-day TTL deletes it within a minute. Decision D3 handles this.

## 3. Decisions for the owner

| # | Decision | Recommendation | Why it matters | Needs an ADR? |
|---|---|---|---|---|
| D1 | **Who writes the telemetry history in MongoDB?** | The **telemetry worker**, alone, in its own database `telemetry`, as its own user `telemetry_writer` (role `readWrite` on `telemetry` only; **as implemented in H1, after the security review:** a custom role `telemetry_samples_writer` with `insert` on `telemetry.samples` only). The fleet agent's `fleet_agent` database and users are untouched. Analytics (Phase 4+) would get a read-only user later | ADR-0007 already names the worker as the owner. One MongoDB server, two databases, two owners, no shared user: single writer per store holds. The worker never logs in as root | No. An update to [data-architecture.md](../architecture/data-architecture.md) §1 |
| D2 | **Who creates the `telemetry` database, the collection, the index and the user?** | A setup command in the worker package, `robofleet-telemetry-worker-db`, idempotent, run as root once: by hand in compose, as a Helm hook Job in the cluster. The same pattern as `robofleet-fleet-agent-mongo-db` | The running worker then needs no admin rights. Creating the collection at worker start would need `createCollection` and `createIndex` rights at run time | No |
| D3 | **The time-series time field** (the TTL trap of §2) | `timeField: "ingested_at"` (the worker's wall clock at insert), `metaField: "meta"`, TTL 30 days on it; keep `occurred_at` as a normal field with a secondary index `{ "meta.robot_id": 1, "occurred_at": -1 }` | TTL works with the simulated clock. Cost: range queries on event time cannot use the time-series bucket pruning. That is fine at 15 events/s. Alternative: a wall-clock `occurred_at` in the simulator's Kafka mode, which changes what the field means and touches the determinism story | No. Recorded in data-architecture.md §2, which today shows `timeField: "occurred_at"` |
| D4 | **Retryable errors after the retry budget: DLQ or halt?** | **Halt (as today), never DLQ.** The DLQ is only for errors *caused by the record* (invalid, unknown MAJOR, a write the store rejects). A Redis or Mongo outage is not the record's fault: sending every record to the DLQ during an outage empties the stream into it and breaks per-robot order. Halting keeps the offsets uncommitted, and the restarted pod resumes | ADR-0006 and the event-architecture diagram currently say "attempt ≥ 5 → DLQ". The code already halts after 8 attempts, on purpose | **Yes: amend ADR-0006** (and the diagram in event-architecture.md §5) |
| D5 | **Where does the liveness monitor run, and how are lifecycle events emitted safely?** | Inside the telemetry worker (same process, same consumer). It sees the stream, owns the watermark, and is already the only writer of `live:v1`. Event ids are **deterministic** (UUIDv5 from the robot, the transition and the episode), and the order is **produce, wait for delivery, then compare-and-set in Redis**. Details in step H6 | A separate service would be a second writer of `live:v1` (forbidden by ADR-0007) and would have to consume the topic twice. Random event ids re-emitted after a crash would give duplicate lifecycle rows that the backend's primary key cannot catch (ADR-0012 forbids them) | **Yes: new ADR-0022, "Liveness monitor and lifecycle event emission"** |
| D6 | **Worker rollout with the monitor** | `strategy: Recreate` for the worker Deployment (1 replica), **and** the monitor judges only robots whose partition this instance owns, with the lag gate re-armed on every assignment | The default rolling update briefly runs two workers in the group. The MVP watermark is global per instance (ADR-0012), so two instances could judge the same robot. Recreate leaves a gap of a few seconds with no worker, which only shows as lag | Inside ADR-0022 |
| D7 | **`robot.registered` and the outbox** (Phase 1 plan D2, handed to this plan) | **Not published in Phase 2.** It is a Postgres-backed business event, so publishing it means the transactional outbox, which stays in Phase 4. The lifecycle-events endpoint returns only the events it received; the `robot.registered` value of the openapi enum stays unused and is documented as such | Publishing it now without an outbox is a silent dual write. Bringing a minimal outbox forward is about 2 more days | No, if deferred. **Yes** if the owner wants the outbox now |
| D8 | **Backend readiness and Kafka** | `/health/ready` does **not** depend on Kafka. A Kafka outage delays lifecycle history; the REST API keeps serving. The consumer logs and reconnects | ADR-0012 lists Kafka among the readiness checks. Readiness on Kafka would take the whole API out of the Gateway when only one background consumer is affected | **Yes: a short amendment to ADR-0012** |
| D9 | **The Node Kafka client in Linux** | Close the ADR-0013 gap in step H7: the backend image (K1) runs the lifecycle consumer in the kind cluster and in a Linux CI job | ADR-0013 says the Node client was never run in a Linux container | No; the result is appended to ADR-0013 |
| D10 | **The minimum useful cut and its order** | See §5. Default: history + dedupe + DLQ first, then STALE/OFFLINE. Alternative: STALE/OFFLINE first | The two sources disagree: this brief puts Mongo/dedupe/DLQ first, while [kubernetes-plan.md](kubernetes-plan.md#suggested-order-after-kubernetes) suggests the OFFLINE monitor first. The owner picks one, and the other document is updated to match | No |

## 4. Steps

Each step is one pull request on a branch named after its feature (for example `feat/telemetry-history-store`). Each one changes the code, the compose setup **and** the Helm chart together, so the cluster never falls behind. NetworkPolicies are not enforced on the laptop's kind cluster (ADR-0021, K6), so a missing flow fails no test there: every step re-runs the K6 static check of the rendered policies against the flow table.

Sizes: S ≤ ½ day, M ≈ 1 day, L ≈ 2–3 days (rough estimates).

```mermaid
flowchart LR
  H1[H1 Mongo store setup<br/>S] --> H2[H2 batched history<br/>M] --> H3[H3 dedupe<br/>S] --> H4[H4 DLQ<br/>M]
  H4 --> C1{{minimum cut A}}
  C1 --> H5[H5 STALE/OFFLINE in Redis<br/>M] --> C2{{minimum cut B}}
  C2 --> H6[H6 lifecycle events<br/>M] --> H7[H7 backend consumer + endpoint<br/>M/L] --> H8[H8 DLQ replay CLI<br/>S]
  H8 -.optional.-> H9[H9 pause/resume<br/>M]
```

### H1: Telemetry history store (P2-01), size S

> **Status: Implemented (2026-12-17), one acceptance criterion not verified.** Verified: unit tests (settings, published-password refusal, the decision on an existing collection, exit codes, no secret printed) and a Testcontainers test against `mongo:8.0.40 --noscripting`: `samples` is time-series (`ingested_at`, `meta`, `seconds`) with TTL 2,592,000 s and the index; a second run leaves the options, indexes, the role's privileges and the user's roles unchanged; a new TTL is applied in place (`collMod`); a new password replaces the old one (the old one fails with code 18); `telemetry_writer` (custom role `telemetry_samples_writer`, only `insert` on `telemetry.samples`) can `insert_many` into the time-series collection and gets code 13 for find, update, delete, drop, create_index, create_collection, another collection, and on `fleet_agent`, `admin` and another database; **measured limit:** after an administrator drops `samples`, a writer insert re-creates it as a plain collection (the `insert` action allows implicit creation), and the next setup run refuses it (exit 1); a `samples` of another shape stops the command (exit 1) untouched. `helm lint` and `helm template` pass (default and kind values; 16 NetworkPolicies). **Not verified: "`helm upgrade` runs the Job and it completes"** (the kind cluster was not started). Deviations from the text below: the dev flag is `TELEMETRY_ALLOW_DEV_SECRETS`; `TELEMETRY_MONGO_URL` is deferred to H2 (nothing reads it in H1); the chart is bumped to 0.8.0. The security review replaced the built-in `readWrite` (which also grants find, update, remove, create and drop inside `telemetry`) with that insert-only custom role.

- **What:** the `telemetry` database in MongoDB, a time-series collection `samples` with a 30-day TTL, a secondary index, and the `telemetry_writer` user. Nothing writes to it yet.
- **How:** the new command `robofleet-telemetry-worker-db` (worker package, `pymongo` sync client, as root):
  - creates the collection only if it is missing (`timeseries: { timeField: "ingested_at", metaField: "meta", granularity: "seconds" }`, `expireAfterSeconds: 2592000`), per D3;
  - creates the index `{ "meta.robot_id": 1, "occurred_at": -1 }`;
  - creates or updates `telemetry_writer` with `readWrite` on `telemetry` only, and resets its password from the environment on every run (implemented instead: the insert-only custom role `telemetry_samples_writer`, created after the collection and before the user);
  - refuses a published example password unless a dev flag is set (the same rule as the fleet agent's setup commands).
- **Document shape (proposed):** `{ ingested_at, occurred_at, event_id, event_type, meta: { robot_id, site_id, schema_version }, ...measurements flattened from the payload }`. Heartbeats are stored as well, with no measurements, so the history shows gaps.
- **Contracts:** none. The document is a private storage shape, not a Kafka message.
- **Compose:** no new service; the existing `mongo` hosts both databases. Update its comment (two databases, two owners). New `.env.example` variables: `TELEMETRY_MONGO_ADMIN_URL` (setup only), `TELEMETRY_MONGO_WRITER_PASSWORD`, `TELEMETRY_MONGO_URL` (no credentials in it, the same rule as `REDIS_URL`), `TELEMETRY_HISTORY_TTL_S`.
- **Helm:**
  - a new hook Job `telemetry-mongo-db` with the worker image and a `wait-for-mongo` init container, copied from `fleet-agent-mongo-db.yaml`, with a weight that runs after `kafka-topics` (check it against the existing weights);
  - a new Secret key `telemetry-mongo-writer-password` in `scripts/k8s-secrets.mjs`;
  - NetworkPolicy: MongoDB ingress from that Job (`jobs.yaml`, `stores.yaml`).
- **Acceptance:** a Testcontainers test (`mongo:8.0.40`, the image the fleet agent tests already use) runs the command twice. The second run changes nothing. The collection options show the time-series, the TTL and the index. `telemetry_writer` can insert into `telemetry.samples` and **cannot** read `fleet_agent`. `helm upgrade` runs the Job and it completes.
- **Files:** `apps/telemetry-worker/src/robofleet_telemetry_worker/mongo_setup.py` (new), `pyproject.toml` (script + `pymongo`), tests, `.env.example`, `infrastructure/compose/compose.yaml` (comment), `infrastructure/helm/robofleet/templates/jobs/telemetry-mongo-db.yaml` (new), `values.yaml`, `templates/networkpolicies/{jobs,stores}.yaml`, `scripts/k8s-secrets.mjs`, `docs/architecture/data-architecture.md`, the worker README, `infrastructure/helm/README.md`.
- **Trade-off:** one MongoDB server shared by two owners saves about 768 MB of RAM against a second StatefulSet. Isolation is by database and user, not by process. A noisy telemetry writer can slow the fleet agent's reads. That is acceptable on a laptop and noted for Phase 8.
- **What it teaches:** time-series collections (buckets, `metaField`, `granularity`), TTL, least-privilege database users, idempotent setup as a Helm hook.

### H2: Batched history writes (P2-02), size M

> **Status: Implemented (2026-12-17); not run in the kind cluster.** Verified by unit tests with fakes and by Testcontainers (`apache/kafka:4.4.0`, `redis:8.12.0-alpine`, `mongo:8.0.40 --noscripting`, the store prepared by `apply_all`, the worker logged in as `telemetry_writer`):
> - **N events in → N documents** (E1), with the shape below and `ingested_at` from the worker's clock;
> - **MongoDB stopped mid-run, then started** (E4 for MongoDB): during the outage the worker retries the insert, writes nothing to Redis and commits nothing past the last stored batch; after the restart every record is committed and every `event_id` is in `telemetry.samples` (duplicates allowed, no gap);
> - **SIGTERM (CTRL_BREAK_EVENT on Windows) in the middle of a 3,000-record backlog:** exit 0, and every record below each committed offset has its document;
> - a wrong writer password: exit 1, the password never printed;
> - **a real partial bulk failure** on the time-series collection (§6 "to verify"): `insert_many(ordered=False)` with a document missing its time field fails that document alone, by its index, with code 2 `BadValue` (measured; in the permanent list, so non-retryable), and stores the others;
> - **after the security review (same day):** a record value or encoded document above `TELEMETRY_MAX_RECORD_BYTES` (64 KiB) is invalid, checked before JSON parsing; each document is BSON-encoded in `prepare`, so an unencodable one is an invalid record, not a batch-wide `StoreFatalError` (measured: a huge JSON integer in a float field arrives as a float, 1e30, and encodes); the per-document classification is inverted (only codes 2, 121 and 10334 are permanent, every other code is retryable, then exit 1); "not primary" errors and unexpected errors are logged by class and code only; only the MongoDB hosts are logged, and `auth*`/`*Password` URL options are refused; the librdkafka pre-fetch queue is capped at 16 MiB;
> - **the commit invariant with fakes, checked at the moment of every commit**, on every path of the list below (outage retried, lasting outage, partial failure, rejected document, stop during a backoff, stop after the insert, stop before it, the 10 s finish budget after a stop, deadline rewind, revoke, lost).
>
> `helm lint` and `helm template` pass (kind and default values; 16 NetworkPolicies; the rendered worker egress and MongoDB ingress were checked by a short script, not by the K6 flow script, which is not in the repository).
>
> **Decisions and deviations from the text below:**
> - **Document shape:** no `meta.site_id` (neither the telemetry envelope nor its payload carries one; adding it is a contract change); `sequence` and `boot_epoch` added (they tell a duplicate from a gap). Only fixed key names, never one taken from the payload. A sequence beyond a BSON int64, or a NaN/infinite number anywhere in the document, makes the record invalid (skipped) before the insert. **Behaviour change:** a schema-valid event with `sequence` ≥ 2^63 was applied to the live state in Phase 1; it is now invalid, so its live write is skipped too.
> - **SIGTERM:** a stop that arrives while `consume()` waits leaves the batch untouched; one that arrives after the insert lets the batch go on with its Redis writes (avoids duplicates on redelivery) for at most 10 s (`stop_finish_budget_s`, so a slow but answering Redis cannot push the shutdown past the 30 s grace period: 10 s + one 5 s call + commit and close); a stop during any store backoff abandons the rest of the batch uncommitted (redelivered: duplicate documents, never a gap).
> - **A document rejected for good** halts the worker as a poison record (exit 3) after the records before it are written and committed (the existing poison handling); the batch's retryable failures are retried first. H4 replaces the halt with the DLQ.
> - **A refusal of the whole call** (login or right refused, codes 18/13; any other non-transient server error; a document the client cannot encode) is `StoreFatalError`: exit 1, no retry, not poison (not the fault of one record).
> - **Durability:** write concern `j: true` (with `w: 1` alone a mongod crash could lose up to the journal interval after the commit: a gap). Driver retries off (`retryWrites=false`), 5 s timeouts, so the worker's backoff is the only retry layer. A write concern error retries every other document of the batch (duplicates, never a gap); code 11000 counts as stored.
> - **No time-series check at worker start:** it needs `listCollections`, which the insert-only `telemetry_writer` does not have; the role was not widened. The start-up check is a `ping` that logs in. The setup command stays the shape check.
> - **Liveness unchanged (240 s):** the 150 s batch deadline counts from the start of the batch, so it includes the insert's retries; the worst gap between beats stays about 206 s.
> - **`pnpm demo`** runs `robofleet-telemetry-worker-db` after the seed, as a required step (a failure stops the demo and names the variables), not behind `--no-assistant`.
>
> **Not verified:** a `helm upgrade` in kind (cluster not started); the worker's memory with the MongoDB client (requests and limits unchanged); a retryable per-document error and a write concern error from a **real** server (only faked: the classification is unit-tested against PyMongo's own error classes); an unclean mongod crash (the outage test stops the container cleanly); throughput.

- **What:** the worker writes every valid event to `telemetry.samples` in batches, and commits an offset only after its document is in MongoDB.
- **How (the main refactor of the phase):**
  - **The poll batch becomes the write batch.** `consume(num_messages=500, timeout=0.2)` already means "500 records or 200 ms, whichever comes first", the batch rule of data-architecture.md. No second buffer and no timer are needed.
  - Per batch, in this order:
    1. validate every record;
    2. `insert_many(ordered=False)` of the valid ones;
    3. the Lua live update, per record;
    4. mark the offsets as pending;
    5. commit (still every 100 records or 1 s).
  - **The new commit invariant:** an offset is pending only when **every** side effect of its record is durable (Mongo flushed, Redis applied, and from H4, DLQ delivery confirmed). That is the rule to test.
  - Mongo errors are classified like Redis ones:
    - connection errors and timeouts are retryable, with the same bounded backoff, then a halt (D4);
    - a partial `BulkWriteError` retries only the failed documents (to verify, see §6), so the retry does not duplicate the ones that succeeded;
    - a document error that a retry cannot fix makes the record poison (H4 routes it to the DLQ).
  - **Rebalance and shutdown:**
    - on revoke, the batch in hand is finished, then committed (the loop is already between batches when the hook runs);
    - on lost, pending offsets are dropped, and the new owner rewrites those records (accepted duplicates, see H3);
    - on SIGTERM, the current batch is finished or abandoned uncommitted, then the worker commits and closes; this must fit in `terminationGracePeriodSeconds: 30`;
    - records rewound by the batch deadline were never written, so they are never marked pending.
  - The worker uses PyMongo's async client (`AsyncMongoClient`, to verify), never a blocking call on the event loop.
- **Ordering:** order holds per `robot_id` key within `robot.telemetry.v1`. Batching does not change it: one partition is handled by one task, in offset order.
- **Compose:** worker variables `TELEMETRY_MONGO_URL`, `TELEMETRY_MONGO_WRITER_PASSWORD`, `TELEMETRY_BATCH_MAX_RECORDS`, `TELEMETRY_BATCH_MAX_WAIT_MS`.
- **Helm:**
  - the worker ConfigMap gets the new variables, and the Deployment gets the password from the Secret;
  - NetworkPolicy: worker egress to `mongo:27017` and MongoDB ingress from the worker;
  - re-check `healthMaxAgeSeconds.liveness` (240 s) against the new worst case (batch deadline + Mongo backoff);
  - re-measure the worker's memory and update its requests and limits.
- **Acceptance (Testcontainers):**
  - N events in → N documents;
  - stopping MongoDB mid-run → retries, no commit past the failure, and after the restart N documents, possibly with documented duplicates and never with gaps;
  - SIGTERM mid-batch → exit 0 and no committed offset without its document;
  - unit tests of the commit invariant with fakes.
- **Files:** `application.py`, `kafka_consumer.py` (batch size and wait), new `mongo_store.py`, `config.py`, `__main__.py`, tests, `.env.example`, Helm `telemetry-worker/{configmap,deployment}.yaml`, `values.yaml`, `networkpolicies/{apps,stores}.yaml`, README.
- **Trade-off:** blocking per batch is simple and keeps memory bounded. It costs throughput, because Mongo and Redis are written one after the other. A pipelined design (decouple polling from writing) is faster but needs a buffer, its watermarks and pause/resume (H9). Measure first.
- **What it teaches:** at-least-once with two stores; why "commit after side effects" gets harder with batching; partial bulk failures.

### H3: Dedupe by `event_id` (P2-03), size S

> **Status: Implemented (2026-12-22); not run in the kind cluster.** Verified by unit tests with fakes (`test_worker_dedupe.py`, the commit invariant checked at every commit) and by Testcontainers (`apache/kafka:4.4.0`, `redis:8.12.0-alpine`, `mongo:8.0.40 --noscripting`):
> - **replaying the same 31 records** (the group seeked back by committing offset 0 between two runs): no new document, no live change (hashes and `live:v1:last_seen`), `records_duplicate` = 31, the offsets committed again, every mark holding its 32-character digest with `0 < TTL ≤ 900`;
> - uncommitted records redelivered after a crash come back `duplicate` (they came back `stale` before, with a duplicate document);
> - **after the security review (S1):** one `event_id` reused by another robot, and by the same robot with other content, in one run: all three records written and applied, one `records_id_collision`;
> - copies of one `event_id` in one run are written once; a wrong-type `dedupe:v1:*` key halts the worker as a poison record (nothing committed, the key untouched); the script marks the `applied`, `stale` and `old_epoch` verdicts with the configured TTL and refuses a wrong-type mark before any write;
> - **a full Redis** (`maxmemory` 1 byte, `noeviction`): the script's `OOM` stays `StoreUnavailableError` (retryable, then a halt), nothing is written, and the read-only pre-check still answers;
> - **sizing, measured:** one mark costs about 185 bytes (growth of `used_memory` over 10,000 marks with their digest and TTL; `MEMORY USAGE` reports 123), so 900 s at 15 events/s (13,500 keys) is about 2.5 MB;
> - **mark last, with fakes:** a stop after the insert and before the live write leaves the document unmarked and uncommitted; its redelivery is written again (one duplicate document, never a gap).
>
> `helm lint` and `helm template` pass (kind values; the ConfigMap renders `TELEMETRY_DEDUPE_TTL_S: "900"`).
>
> **Decisions and deviations from the text below:**
> - **Prerequisite found while starting this step:** the simulator derived its `event_id`s from the scenario seed only, so a restarted simulator repeated the previous run's ids, and this step would have dropped its events (history lost, live state frozen on the old boot epoch) for the whole TTL. Fixed first, in the simulator (PR #55: ids seeded with the boot epoch).
> - **Key scope and value (security review S1, deviation from `dedupe:v1:{event_id}` = `1`):** the key is `dedupe:v1:{robot_id}:{event_id}` (robot_id checked against the RobotId pattern, the event_id against Uuid and lower-cased) and the value is the event's digest (32 hex characters of SHA-256 over robot_id, boot_epoch, sequence, occurred_at). With a global key holding `1`, any Kafka producer could suppress another robot's genuine events by sending their predictable ids first (no Kafka ACLs until Phase 8). A record is a duplicate only when its digest matches; another digest is an **id collision**: logged (topic, partition, offset only), counted as `records_id_collision`, processed normally, the mark keeping its first writer (NX). Residual: same-robot spoofing with identical content, closed only by Kafka SASL/ACLs (security-architecture.md §5); filling Redis with forged marks (about 800 events/s at 900 s), documented with its Phase 8 mitigations.
> - **Pipelined `GET`, not `EXISTS`** (first written with `TYPE`, replaced by `GET` to read the digest): `EXISTS` is 1 for a key of any type, so a wrong-type key would silently drop the record as a "duplicate". A `WRONGTYPE` reply concerns its key alone (`raise_on_error=False`) and reads as not done: the record goes on and the script refuses it (`WRONGTYPE`, poison, like the other wrong-type keys). A refusal of the whole check (e.g. `NOPERM`) is fatal (exit 1), not a poison record. Its outages use the same bounded backoff before anything is written; a stop during it leaves the batch unwritten and uncommitted.
> - **The mark is set on every verdict** of the script (`stale` and `old_epoch` included), since the script runs only after the record's document is stored. Invalid and ignored records are neither checked nor marked.
> - **Within one batch, the first copy of a (robot_id, event_id) wins**; a later copy with the same digest is `duplicate`, with another digest a collision (decided in memory, one Redis lookup per distinct mark). Across partitions (the same event under another key) a copy can be committed as `duplicate` while the first copy is still uncommitted: nothing is lost, the first copy's offset is redelivered if it fails.
> - **`duplicate` is a terminal outcome handled in the offset-order loop**, so a duplicate's offset is pending only after every record before it is done (the H2 commit invariant).
> - **`TELEMETRY_DEDUPE_TTL_S`:** default 900, range 300–3,600 (300: a rebalance redelivery comes within `max.poll.interval.ms`; 3,600: 54,000 keys at 15 events/s, about 10 MB at the measured cost, inside 128 MB; a halt and a restart or CrashLoopBackOff can redeliver later than 300 s, which only costs duplicate documents). Helm: `apps.telemetryWorker.dedupeTtlSeconds` (chart version not bumped).
> - **Stats:** a new `worker stats` log line every 60 s (none existed) with the stop log's counters, `records_duplicate` and `records_id_collision` included.
> - **A record whose live write is refused** (poison, exit 3) has its document written and no mark, so each restart writes it again until H4's DLQ.
>
> **Not verified:** a `helm upgrade` in kind (cluster not started); the real OOM path against the compose or chart Redis (`maxmemory 128mb`; tested with a 1-byte limit on the test container); a replay later than the TTL and a replay after a Redis restart (documented duplicates, not tested); throughput and memory under load.

- **What:** a replayed event (redelivery after a crash, a rebalance, a DLQ replay) is skipped before it reaches MongoDB, and a counter shows it.
- **How:**
  - Before the insert, one pipelined `EXISTS dedupe:v1:{event_id}` per batch drops the events already done.
  - **After** the Mongo flush, the Lua live-update script also runs `SET dedupe:v1:{event_id} 1 NX EX 900`, in the same atomic script.
  - **Why the mark comes last:** if the worker marked first and then crashed before the insert, the redelivered record would be skipped and its history lost. Marking last leaves the opposite window: a crash between the insert and the mark gives one duplicate document. ADR-0006 already accepts that.
- **Be honest about the gain:** the live state is already idempotent through the `(boot_epoch, sequence)` guard. Dedupe protects the **history** and gives the metric. Residual duplicates:
  - a replay later than 15 minutes;
  - any replay after a Redis restart, since Redis has no persistence by design (ADR-0007).
- **Sizing:** 5 robots × 3 events/s × 900 s ≈ 13,500 keys, a few MB, well inside Redis' `maxmemory 128mb noeviction`. At the L2 target (10k events/s) it would be about 9 M keys: it would not fit, and the TTL or the design would have to change (a Phase 8 note). With `noeviction`, a full Redis returns OOM, which the worker treats as retryable, so it stalls visibly instead of dropping events.
- **Metric:** a `records_duplicate` counter in the worker's stop log and in a periodic stats log line. A Prometheus metric waits for Phase 8.
- **Compose / Helm:** `TELEMETRY_DEDUPE_TTL_S` in `.env.example` and the worker ConfigMap. No new flow.
- **Acceptance:** replaying the same batch twice (by seeking the consumer back) → no new document and no live change, and the duplicate counter = batch size. The Lua script still checks key types before any write.
- **Files:** `redis_store.py` (script and pipeline), `application.py`, tests, data-architecture.md (`dedupe:*` becomes Implemented).
- **Alternative considered:** a regular (not time-series) collection with `_id = event_id` would make the insert itself idempotent, with no Redis key and no window. It costs time-series compression and bucketing, and it changes ADR-0007's choice. It is worth considering if the residual duplicates become a problem.
- **What it teaches:** where idempotency lives (which key, which store, which moment), and why the order of "mark" and "write" decides between loss and duplication.

### H4: DLQ, error classification and backoff (P2-04), size M

> **Status: Implemented (2026-12-22); not run in the kind cluster.** Verified by unit tests with fakes (`test_worker_dlq.py`, the commit invariant asserted at every commit; `test_worker_dlq_producer.py`, the header contract and the producer with a fake `Producer`) and by Testcontainers (`apache/kafka:4.4.0`, `redis:8.12.0-alpine`, `mongo:8.0.40 --noscripting`): each invalid fixture of the two handled event types, sent between two valid records on one partition, lands in the DLQ with its exact bytes, key, original header and the seven DLQ headers, and every valid record after it is applied, stored and committed; a wrong-type robot hash and a wrong-type dedupe key give `live_write_rejected` DLQ records, not a halt; a DLQ that cannot be written halts the worker with nothing committed at or past the poisoned offset; the worker keeps going after 1,000 poison records. No new dependency (`confluent-kafka==2.16.2` was already one; its `Producer` API was checked against the installed 2.16.2 stubs and docstrings, Context7 being unavailable in this session). Decisions and deviations:
> - **Classification as specified**, with three `error.class` values instead of the old `non_retryable` / `retries_exhausted` enum (D4 removes the second): `invalid_record`, `history_document_rejected`, `live_write_rejected`. The asyncapi `DeadLetter` contract was updated, `consumer.group` made required, and every value is sent as a string (partition and offset as decimal strings).
> - **An unexpected exception while applying a record (a bug) halts the worker (exit 1), it is not dead-lettered.** The table above lists "a bug" under DLQ; dead-lettering a bug would send every record to the DLQ. Only `StoreRejectedError` (WRONGTYPE, a reply outside the protocol) is dead-lettered.
> - **Security review fixes (2026-12-22):** S1, Redis errors that refuse every record (`NOPERM`, a Lua runtime error, `NOSCRIPT`, an unknown code) now halt (exit 1) and `BUSY`/`LOADING`/`MASTERDOWN`/`CLUSTERDOWN`/`TRYAGAIN` are retried, instead of all being dead-lettered (a drain of the stream); MongoDB code 121 with a broken validator stays a documented residual risk. S2, a letter too large for the DLQ (a compressed record that decompresses to more, huge headers or key, or `MSG_SIZE_TOO_LARGE`) goes as a stub (no value, `original.truncated`, `original.value.bytes`) instead of halting on every restart; the producer compresses with zstd. N1, unreadable original headers are dropped and flagged (`original.headers.dropped`) instead of crashing the poll loop (checked with a fake message only: a real non-UTF-8 header name was not produced). N2, the DLQ topic is capped at 512 MiB (`retention.bytes`, 64 MiB segments). N3, the memory comment in values.yaml now says the 16 MiB prefetch bound is on fetched (possibly compressed) bytes. N4, `TELEMETRY_DLQ_TOPIC` must start with `dlq.`. N5, a calendar-invalid `occurred_at` no longer quotes the parser's text. N6, `smoke.sh` also checks `max.message.bytes` and `retention.bytes`. Tested by unit tests and one more Testcontainers test (a gzip record that decompresses to 3 MB goes as a stub, the next record applied).
> - **No dedupe mark for a dead-lettered record:** the mark means "document stored and live write done", and a DLQ'd record has neither; an invalid one has no trustworthy `event_id`. A replay after the fix (H8) is processed once, a second replay within the TTL is a duplicate. Marking it would make the first replay a duplicate and lose it. Cost: a record refused by the live write already had its document stored, so its replay adds one duplicate document.
> - **One DLQ send per batch** for the invalid and history-rejected records (delivery reports awaited together, only the unconfirmed letters retried); a live write refused during the per-record loop is sent on its own. The commit invariant becomes: an offset is pending only when its document and live write are done, **or** its DLQ delivery is confirmed.
> - **`error.message`** is built from safe parts only: the worker's validation reason (Pydantic messages without input values, as already logged), `history document rejected (code N)`, or `live-state store rejected the write: CODE` with the Redis error code alone (`StoreRejectedError.reason`; the reply names keys and is only logged). Printable ASCII, capped at 512 characters. **Original headers that reuse a DLQ header name are dropped** (anti-spoofing; a re-dead-lettered replay keeps one value per header).
> - **Producer:** `message.timeout.ms=5000` (librdkafka's default of 300 s equals `max.poll.interval.ms`), `linger.ms=0`, `message.max.bytes=1100000`; the DLQ topic also gets `max.message.bytes=1100000` in compose and Helm (not in the text above) so a 1 MiB original plus the headers never halts the worker on every restart. The worker checks at startup that the DLQ topic exists (exit 1 otherwise).
> - **Jitter:** `retry_delay`: 200 ms × 2^n plus up to 50 % (`retry_jitter_ratio`), never above 5 s; used by the dedupe check, the insert, the DLQ send and the live write. Budget per chain: at most about 19 s of waits plus the timeouts (about 60 s; 67 s for the DLQ).
> - **Liveness:** a live write refused past the 150 s batch deadline rewinds the rest of the batch instead of starting a DLQ chain, so a live-store chain plus a DLQ chain never add up: the worst gap between health beats is about 217 s, under the 240 s liveness probe and the 300 s `max.poll.interval.ms`.
> - **The DLQ-failure test uses a DLQ topic that does not exist** (auto-creation off) instead of stopping Kafka, as allowed by the brief: deterministic, and the consumer keeps its broker. Stopping the broker itself was not tested.
> - **`robot.disconnected--unknown-reason`** (an event type the worker ignores) is not one of the dead-lettered fixtures: unknown types stay ignored, as specified. 15 fixtures are.
> - **Exit code 3 is gone** (`PoisonRecordError` removed). Chart version 0.9.0.
>
> **Measured** (Testcontainers on the dev laptop, one run, not a benchmark): 1,000 poison records then one valid record, dead-lettered and applied in 1.2 s (inside the full suite) and 4.2 s (alone, on a freshly started broker), from the worker start (consumer join included). **Not verified:** a `helm upgrade` in kind (the cluster is running, but the worker image was not rebuilt and loaded, and changing the owner's running cluster is outside this step); the compose `kafka-init` and `smoke.sh` against a running stack (`pnpm infra:up` was not run here); a broker outage during a DLQ send; DLQ throughput under load; the DLQ replay (H8).

- **What:** invalid and poison records go to `dlq.telemetry-ingest`, and the worker carries on instead of skipping silently or halting.
- **How:**
  - **Classification:**

    | Error | Class | Action |
    |---|---|---|
    | Undecodable, not an object, unsupported MAJOR, schema-invalid, non-finite number, `aggregate_id` ≠ `robot_id` | non-retryable, record-caused | DLQ |
    | The store rejects the write (`WRONGTYPE`, a script error, a Mongo document error) | non-retryable, record-caused or a bug | DLQ (today: halt, exit 3). Note: a `WRONGTYPE` key sends **every** later record of that robot to the DLQ until the key is fixed; they are then replayed with H8 |
    | Unknown event type | not an error | ignored, as today (the topic may carry future types) |
    | Redis or Mongo unavailable, timeout, `READONLY`, `OOM` | retryable, environment-caused | backoff 200 ms × 2^n with jitter, cap 5 s, bounded; then **halt, no DLQ** (D4) |
    | DLQ produce fails | retryable | the same backoff; then halt **without committing** the poisoned offset |

  - **Producer:** the classic `confluent_kafka.Producer` (ADR-0013, finding 1), `acks=all`, idempotence on, served by a periodic `poll(0)`. The worker waits for the delivery report before marking the poisoned offset as pending. It flushes the producer on shutdown.
  - **DLQ record:**
    - the original key and the **original value bytes, unchanged**, so a replay keeps its `event_id`;
    - the original headers;
    - the error headers of event-architecture.md §5: `error.class`, `error.message` (capped, never the payload), `original.topic`, `original.partition`, `original.offset`, `failed_at`, plus `consumer.group`.
  - **Jitter:** the current backoff has none; this step adds it (ADR-0006).
  - **Exit code 3 (poison)** goes away; the README's exit-code list is updated.
- **Contracts:** the DLQ is the one topic whose values are **not** schema-validated, on purpose (they are the bad records). Its header contract is documented in `docs/contracts/asyncapi.yaml` and event-architecture.md §5, and checked by a unit test. No JSON Schema change.
- **Compose:** `kafka-init` creates `dlq.telemetry-ingest` (1 partition, 14 d, `cleanup.policy=delete`). `smoke.sh` checks it. New variable `TELEMETRY_DLQ_TOPIC`.
- **Helm:** the same topic in `values.jobs.kafkaTopics.topics`; the variable in the worker ConfigMap. No new flow (the worker already reaches Kafka).
- **Acceptance (Testcontainers):** each invalid fixture of `packages/event-contracts/examples/invalid`, sent between two valid records, lands in the DLQ with all headers and the exact original bytes, and the valid record after it is applied and committed. A `WRONGTYPE` key gives a DLQ record, not a halt. Stopping Kafka while a DLQ produce is pending → no commit of that offset. The worker keeps going after 1,000 poison records.
- **Files:** new `dlq_producer.py`, `application.py`, `__main__.py`, `config.py`, tests, `compose.yaml`, `smoke.sh`, `values.yaml`, worker ConfigMap, asyncapi.yaml, event-architecture.md, ADR-0006 amendment (D4), README.
- **Trade-off:** blocking retries stall one partition while they run. That is fine because an environment error hits all partitions anyway. Non-blocking retry topics stay out until a measurement asks for them (ADR-0006).
- **What it teaches:** retryable vs non-retryable errors, why a DLQ must not swallow outages, why a DLQ record must be replayable byte for byte.

**→ Minimum useful cut A ends here** (H1–H4): history, dedupe and DLQ, about 3 days.

### H5: Liveness monitor, STALE and OFFLINE in Redis (first half of P2-06), size M

> **Status: Implemented (2026-12-23); not run in the kind cluster.** [ADR-0022](../architecture/adr/0022-liveness-monitor-and-lifecycle-events.md) records D5 and D6 (Proposed, to be completed in H6). Verified by unit tests with fakes and a fake monotonic clock (`test_worker_liveness.py`: 25 tests of the pure rules; `test_worker_liveness_monitor.py`: 17 tests of the monitor in the consume loop; the adapter, lag and settings tests in `test_worker_adapters.py`) and by Testcontainers (`apache/kafka:4.4.0`, `redis:8.12.0-alpine`, `mongo:8.0.40`) with the **simulator's own** warehouse-1 events (`Simulation` with an in-memory sink, `--real-time-factor 0`, an explicit boot epoch), fed to Kafka in 1 s steps of event time over 3 partitions, each step waiting on the worker's counters and a completed liveness round at its newest event time (no wall-clock assertion): robot 3's `network_drop` turns it STALE, OFFLINE, then ONLINE while the four others stay ONLINE; a worker restart mid-run (a 20 s backlog read 20 records per poll; worker A stopped gracefully, or as a crash that never committed, its records then redelivered to B as duplicates) and a simulator restart mid-run (newer boot epoch, clock back 50 s, the second run fed with **no gap**) move nobody. A mutation check (the boot-epoch reset removed, then the lag gate removed) makes those tests fail, unit and integration. No new dependency; no contract change. Context7 was not available in this session (it needed a sign-in): the `AIOConsumer` API was checked in the installed confluent-kafka 2.16.2 source and with the probe below, and redis-py 8.2's `zrangebyscore` against a real Redis (Testcontainers). Decisions and deviations:
> - **Lag measure: the real `AIOConsumer` API** of confluent-kafka 2.16.2 (`position()`, `get_watermark_offsets(cached=True)`, `committed()`, all run in its executor), not the poll-count fallback. Measured on `apache/kafka:4.4.0` with a scratch probe: the cached (low, high) marks are -1001 until the first fetch response and update on every one; a partition's position stays -1001 until a record of it is consumed (also after a restart with nothing new, and after a seek), so the committed offset (one OffsetFetch for all such partitions, at most once per assignment, cached), or the low watermark when nothing was committed, stands in. Unknown or failed reads count as "not caught up".
> - **The gate is continuous, not latched:** armed at start, on each assignment and on a boot-epoch reset, cleared by a caught-up poll, **and** each round needs the latest poll to be caught up. The text above clears it once; a mid-run backlog (after a store stall) read partition by partition would then race the global watermark ahead and mark robots OFFLINE for nothing. Its integration test without the gate failed all three scenarios.
> - **Boot epoch:** any record (telemetry or heartbeat, not only a heartbeat) with a newer epoch resets the watermark; the first epoch an instance sees only initialises it (no re-arm, it is not a restart); a record of an older epoch never moves it.
> - **A third setting, `LIVENESS_FALLBACK_AFTER_S`** (default 0, 0–3,600): how long the watermark must stand still, once caught up, before the elapsed monotonic time is added. The E5 test sets it to 600 s, as the plan asks; 0 in compose and the chart (a stopped simulator turns its fleet STALE in 3 s and OFFLINE in 10 s). Time spent lagging never counts.
> - **One `ZRANGEBYSCORE`** below `watermark - stale` instead of one per threshold; the age decides STALE or OFFLINE. The compare-and-set script also sets `updated_at` (the worker's wall clock, the schema's meaning), checks the key types first and never creates a hash.
> - **Monitor errors never reach the DLQ:** a Redis outage or a refused read skips the round (one warning per outage, one line when it works again), a refused robot hash skips that robot, a store refusing every call exits 1. The monitor does not retry: the next round (0.5 s later) redoes the work, and a lasting outage halts the worker through the next batch's live writes as before.
> - **Settings:** `LIVENESS_STALE_AFTER_S` 2–300 (2 s minimum: the simulator heartbeats at 1 Hz), `LIVENESS_OFFLINE_AFTER_S` 3–3,600 and greater than the first (exit 2 otherwise). Counters `liveness_checks`, `transitions_to_stale`, `transitions_to_offline` in the `worker stats` line; each move logged with `robot_id`, from, to, `last_seen_ms`, `watermark_ms`, `age_ms`, `fallback_ms`, never a payload.
> - **Chart 0.10.0:** the three variables in the worker ConfigMap (`apps.telemetryWorker.liveness`), `strategy: Recreate` replacing the K4 rolling-update comment. **Backend and dashboard unchanged:** the backend reads `connectivity` through `HGETALL` and the `live.v1` schema already allows STALE and OFFLINE; the dashboard already colours them.
> - **E6b holds for the clock going back, not for the time away.** With the shipped `LIVENESS_FALLBACK_AFTER_S=0`, a real simulator restart whose gap is longer than 3 s (pod termination, init container, robot registration) shows the fleet STALE, then OFFLINE, until the new run's heartbeats: a flap. So the plan's manual E6b check in kind ("delete the simulator pod") is expected to fail with this default. **Owner decision, open:** keep 0 (a stopped simulator is seen in 3 s) or raise the default above a typical restart gap (no flap, slower detection).
> - **E6 "kill and restart":** the in-process worker A is stopped gracefully, or as a crash that never commits (`_NeverCommits`); the worker process itself is not killed in this test (its SIGTERM path has its own tests).
> - **Security review (2026-12-23, no High finding), fixes applied:** **M2** (a bug): the lag is measured before the batch, so a store backoff of 3 s or more on records that do not advance the watermark made the fleet falsely STALE, then OFFLINE. An iteration that waited a backoff or took 1 s or more is now a *stall*: it closes the gate until the next caught-up poll (never re-arming or disarming it), restarts the fallback count, and no round follows (unit tests: a live-write backoff, a history-flush backoff, a slow successful batch; a mutation check makes them fail). **M1** (one untrusted record controls the watermark): WARNING logs for every epoch reset and for a single record that moves the watermark by more than the OFFLINE threshold; residual risk documented in security-architecture.md §5 and ADR-0022 (closed only by SASL/ACLs in Phase 8 and the Robotics Gateway in Phase 6; a quorum of robots, a median and a cap on the robot map are owner options). **L2:** a refused robot hash is logged once per robot and reason. **L4:** the chart refuses `replicas` other than 1 and liveness values outside the worker's ranges. **Budget:** the lag query makes at most one OffsetFetch, a round gives up after 2 s, so the worst gap between health beats is about 222 s (240 s probe, 300 s `max.poll.interval.ms`).
> - **Known limits (ADR-0022):** one global watermark per instance; the epoch rule fits the simulator, not real robots (Phase 6 needs a per-robot rule); a robot whose last heartbeat was already committed stays ONLINE indefinitely after a worker restart or any rebalance, until it sends again, and records dropped as duplicates are not observed; a Kafka outage looks like silence to the fallback; one compare-and-set per OFFLINE robot per round, and no `LIMIT` on the read.
>
> **Measured** (Testcontainers on the dev laptop, one run, not a benchmark): robot 3's last heartbeat before its drop is at 59.0 s of event time; it was STALE from the step ending at 62.5 s, OFFLINE from 69.5 s, ONLINE again at 90.5 s (targets: 3 s and 10 s after its last heartbeat, ONLINE on its first heartbeat back). The first seven H5 integration tests took 75 s together; the two E6 variants (graceful stop, crash) 73 s. **Not verified:** the dashboard in kind showing robot 3 in red during its drop (the cluster was not touched: no image rebuild, no `helm upgrade`); a broker outage with the fallback on; the monitor's cost at a large fleet size.

- **What:** a robot whose heartbeats stop becomes `STALE` after 3 s and `OFFLINE` after 10 s of **event time**, in the `live:v1` hash. The dashboard already colours both. No Kafka event yet.
- **How (ADR-0012, event time, never the wall clock against `occurred_at`):**
  - **Watermark:** the newest `occurred_at` processed by this instance. It is global per instance in the MVP, and only robots seen on **owned** partitions are judged (D6). The robot → partition map is held in memory and built from the consumed records, because the `last_seen` ZSET has no partition.
  - **The watermark follows the boot epoch.** A restarted simulator replays its scenario clock from 2026-01-01 (ADR-0018), so its event times go *backwards*. A watermark that never moves back would mark the whole fleet OFFLINE until the new run's clock passes the old one. Rule: when a heartbeat carries a boot epoch newer than any seen so far, the watermark is **reset** to that event's `occurred_at` and the lag gate is re-armed. Robots not yet seen in the new epoch keep their old, higher `last_seen` score and look fresh until their first new heartbeat (the Lua script already drops the old score on a newer epoch). This rule fits the simulator, where every robot shares one epoch and one clock. Real robots with their own epochs and clocks (Phase 6) need a per-robot rule, noted in ADR-0022.
  - After each batch, the monitor reads `live:v1:last_seen` (`ZRANGEBYSCORE` below watermark − 3 s and watermark − 10 s) and moves the robot's `connectivity` with a **compare-and-set** Lua script: it changes the state only if the stored `last_seen` score is still the one it judged, so a heartbeat that just arrived always wins.
  - **Lag gate:** no transition until the consumer has caught up (lag about 0) after a start or an assignment, so a restart replays its backlog without flapping. Lag = high watermark − position per owned partition (the `AIOConsumer` API is to verify, see §6). Fallback if it is missing: "caught up" = two polls in a row that return fewer records than the batch size.
  - **Wall-clock fallback** for "every robot on a partition went silent": the watermark stopped moving. Once lag is about 0, the monitor measures **monotonic time since the watermark last advanced** and adds it to the watermark. It never compares `now()` with `occurred_at`, because the simulated clock starts on 2026-01-01.
  - A heartbeat keeps setting `ONLINE` in the existing Lua script (no change in H5).
  - **Kubernetes:** worker Deployment `strategy: Recreate` (D6).
- **Contracts:** none. `STALE` and `OFFLINE` are already in `ConnectivityState`, so `live.v1` accepts them as is.
- **Compose / Helm:** `LIVENESS_STALE_AFTER_S`, `LIVENESS_OFFLINE_AFTER_S` in `.env.example` and the worker ConfigMap; `strategy: Recreate` in the worker Deployment.
- **Acceptance:**
  - unit tests of the watermark, the lag gate, the fallback and the compare-and-set race with a fake clock;
  - Testcontainers with the simulator's `network_drop` (the E5 setup, fallback set long): robot 3 goes STALE, then OFFLINE, then ONLINE when it returns, while the other four stay ONLINE;
  - a worker restart in the middle → no robot leaves ONLINE;
  - a simulator restart in the middle (newer boot epoch, older event times) → no robot leaves ONLINE (E6b);
  - in kind, the dashboard shows robot 3 in red during its drop.
- **Files:** new `liveness.py` (pure domain logic), `redis_store.py` (compare-and-set script), `application.py`, `kafka_consumer.py` (lag), `config.py`, tests, Helm worker templates (including the K4 comment in `telemetry-worker/deployment.yaml` that calls the rolling update safe, which `Recreate` replaces), `values.yaml`, data-architecture.md, event-architecture.md §6, ADR-0022 (D5, D6; written in this step, completed in H6).
- **Trade-off:** in-process is the simplest correct place, but the monitor cannot scale apart from ingestion, and a global watermark is only right with one instance. Per-partition watermarks come before any scale-out.
- **What it teaches:** event time vs processing time, watermarks, why a naive wall-clock monitor marks the whole fleet OFFLINE after every restart.

**→ Minimum useful cut B ends here:** a visible OFFLINE robot, about 4 days in total.

### H6: Lifecycle events on `robot.lifecycle.v1` (second half of P2-06), size M

- **What:** the monitor publishes `robot.disconnected` when a robot goes OFFLINE and `robot.connected` when it comes back, exactly once per episode as seen by an idempotent consumer.
- **How (ADR-0022):**
  - **Topic:** `robot.lifecycle.v1`, key `robot_id`, 3 partitions, 7 days. Per-robot order holds within this topic, so a robot's disconnected and connected events are read in order.
  - **Deterministic event ids (UUIDv5, in a fixed project namespace):**
    - `disconnected` = f(robot_id, "disconnected", boot_epoch, last_seen score);
    - `connected` = f(robot_id, "connected", the disconnected event's id).
    - The current episode is kept in a worker-private key `liveness:v1:robot:{robot_id}`, not in the `live:v1` read-model contract. The backend never reads it.
    - The envelope recommends UUIDv7 (time-ordered). These ids deliberately use UUIDv5: determinism matters more than time order here. ADR-0022 records the deviation.
  - **`occurred_at` of an emitted event is event time, never the wall clock:** the watermark for `disconnected`, the returning heartbeat's time for `connected`. A re-emitted event is then byte-identical to the first one, and the lifecycle history stays on the same clock as `live:v1`.
  - **`robot.connected` is emitted only for OFFLINE → ONLINE.** The schema also allows STALE → ONLINE, but a short STALE blip is not an episode worth recording; "exactly one pair" in E5 depends on this rule.
  - **Order: produce, wait for the delivery report, then compare-and-set in Redis.**
    - A crash after the produce and before the Redis write re-detects the same transition on restart and re-emits the **same** `event_id`. The backend's primary key turns it into a no-op.
    - The reverse order (Redis first) would lose the event on a crash.
  - **For `connected`:** the heartbeat Lua script no longer flips OFFLINE → ONLINE by itself. It reports that the robot was OFFLINE; the worker produces `robot.connected` (with `previous_state` and `offline_duration_s` from event times), then sets ONLINE. A crash in between leaves OFFLINE, and the next heartbeat re-emits the same id.
  - **No outbox, and why:** the worker has no database. Its Redis state is derived and rebuildable, and the deterministic ids make re-emission safe. The outbox is for business events in Postgres (Phase 4).
  - **`robot.status.changed`:** cut by default. Doing it safely needs a read before every telemetry write (produce before apply) on the hot path. It can be added later with the same pattern.
- **Contracts:** none changed. Every emitted event is validated against its schema before it is produced (a unit test with the generated Pydantic models), and the existing fixtures are reused. Headers `event_type`, `schema_version` and `correlation_id`, as in the simulator.
- **Compose:** `kafka-init` creates `robot.lifecycle.v1` (3 partitions, `retention.ms=604800000`). `smoke.sh` checks it. Variable `LIFECYCLE_TOPIC`.
- **Helm:** the same topic in `values.yaml`; the variable in the worker ConfigMap.
- **Acceptance:**
  - `network_drop` → exactly 1 `robot.disconnected` and 1 `robot.connected` for robot 3 and nothing for the others;
  - killing the worker between the produce and the Redis write (fault injection in a test double) → the same `event_id` twice, never two different ids;
  - a worker restart in the middle → 0 events.
- **Files:** `liveness.py`, new `lifecycle_producer.py` (or the H4 producer, shared), `redis_store.py`, `application.py`, tests, `compose.yaml`, `smoke.sh`, `values.yaml`, asyncapi.yaml, event-architecture.md §2/§4/§6 (status), ADR-0022.
- **Trade-off:** deterministic ids make duplicates *recognisable*, not impossible. Kafka may still carry two copies, so every consumer must stay idempotent. This is at-least-once with idempotent consumers, **not** exactly-once.
- **What it teaches:** dual writes without an outbox when the state is derived; deterministic ids; produce-then-commit-state ordering.

### H7: Backend lifecycle consumer and history endpoint (P2-07), size M/L

- **What:** the backend's `fleet` module consumes `robot.lifecycle.v1` (group `fleet-lifecycle`), stores each event once, and serves `GET /api/v1/robots/{robot_id}/lifecycle-events`.
- **How:**
  - **Client:** `@confluentinc/kafka-javascript` 1.11.1, chosen and spiked in ADR-0013 but **not yet a backend dependency** (new dependency, see §6). Manual commit, `auto.offset.reset=earliest`.
  - **Store:** Prisma migration for `fleet.robot_lifecycle_events` (`event_id uuid` PK, `robot_id` FK to `fleet.robots`, `event_type`, `occurred_at`, `payload jsonb`, `received_at`), index `(robot_id, occurred_at desc)`.
  - **Idempotency:** the insert ignores a conflict on `event_id` (Prisma `createMany` with `skipDuplicates`, or a raw `ON CONFLICT DO NOTHING`, to verify). The offset is committed **after** the transaction. A redelivery is a no-op.
  - **Errors (ADR-0013, finding 6: a throwing handler re-reads the message forever):** the handler never throws for a bad record.
    - Schema-invalid, unknown MAJOR, or an unknown `robot_id` (FK violation) → `dlq.fleet-lifecycle` with the same header contract as H4.
    - Postgres unavailable → bounded backoff, then the consumer stops and the readiness of the API is **not** affected (D8). The error is logged with `correlation_id`.
  - **Shutdown and rebalance:** Nest `enableShutdownHooks`; `onModuleDestroy` stops consuming, commits and disconnects. Commit on revoke.
  - **Endpoint:** JWT + RBAC (every role can read, like `GET /robots`), `since` and `limit` validated, newest first, 404 for an unknown robot, matching openapi.yaml. `robot.registered` never appears (D7).
- **Single writer:** the backend `fleet` module is the only writer of `fleet.*` (ADR-0007). The worker never touches Postgres.
- **Contracts:** the backend validates each record against the lifecycle schemas (Ajv, already used by the contract tests; check that it is a runtime dependency) and uses the generated TS types.
- **Compose:** backend variables `KAFKA_BOOTSTRAP_SERVERS` (`127.0.0.1:9092`, ADR-0013), `LIFECYCLE_GROUP_ID`; `kafka-init` creates `dlq.fleet-lifecycle`.
- **Helm:**
  - the backend ConfigMap gets the variables;
  - NetworkPolicy: backend egress to `kafka:19092` and Kafka ingress from the backend;
  - the new DLQ topic in `values.yaml`;
  - the backend image now ships a native module: re-check the K1 image scan and its size.
- **Acceptance:**
  - Testcontainers (Postgres 18.7 + Kafka 4.4.0): the same event twice → one row; an unknown robot → DLQ and the next event is stored; a kill before the commit → after restart, still one row;
  - e2e: 401, 403 never (all roles), 400 on a bad `limit`, 404, the newest-first order;
  - **the consumer runs in the backend container in kind and in a Linux CI job** (closes the ADR-0013 gap, D9);
  - `security-reviewer` pass (a new endpoint plus a new network flow).
- **Files:** `apps/backend/package.json`, new `src/infrastructure/kafka/*`, `src/modules/fleet/*` (consumer, repository, controller, DTOs), `prisma/schema.prisma` + migration, tests, `.env.example`, `compose.yaml`, Helm `backend/configmap.yaml`, `values.yaml`, `networkpolicies/{apps,stores}.yaml`, `apps/backend/README.md`, ADR-0012 amendment (D8), ADR-0013 result.
- **Trade-off:** the consumer runs inside the API process (modular monolith, ADR-0002). A lifecycle backlog then shares CPU with the API. Extracting it would pay off only with real load (Phase 5 criteria).
- **What it teaches:** a TS consumer with manual commits, idempotency through a primary key in the same transaction, why a throwing handler is a poison loop.

### H8: DLQ replay CLI (P2-08), size S

- **What:** `robofleet-dlq-replay` (worker package) re-publishes chosen DLQ records to their original topic after a fix.
- **How:**
  - It reads `dlq.<group>` with a manual partition assignment, never with a committing group, so it does not move any group's offsets.
  - **Filters:** an offset range or an `event_id` list. `--dry-run` is the default and prints metadata only (never the payload, since robot payloads are untrusted).
  - It sends the **original key, value and headers**, plus `replayed_from` (DLQ topic, partition, offset) and `replayed_at`. The target comes from the `original.topic` header and must be in an allowlist (`robot.telemetry.v1`, `robot.lifecycle.v1`).
  - **Idempotency:** the `event_id` is unchanged, so the consumers' dedupe makes the replay safe. A replayed telemetry record is older than the live state, so the guard refuses it for the live view (correct) while the history still gets it.
- **Compose:** a host command (`uv run --env-file .env robofleet-dlq-replay ...`).
- **Helm:** no new object. Run it with `kubectl exec` in the worker pod, which already has the image and the Kafka flow; this is documented in the Helm README. A Job template can come later if replays become routine.
- **Acceptance (Testcontainers):** a record that failed (H4), replayed after the fault is fixed → applied once, with the same `event_id`; replayed twice → still once (within the dedupe window); a target outside the allowlist → refused.
- **Files:** new `dlq_replay.py`, `pyproject.toml` (script), tests, README, event-architecture.md §5.
- **What it teaches:** why the DLQ keeps raw bytes and the original key, and that replay safety comes from consumer idempotency, not from the tool.

### H9: Pause/resume backpressure (P2-05), size M, **optional, cut by default**

- **Why it is optional:** the loop handles one batch at a time and does not poll again until the batch is written, so its own memory is bounded by the batch size. librdkafka's prefetch queue is bounded by its own settings (`queued.max.messages.kbytes`, to verify against the librdkafka CONFIGURATION.md of 2.16). A slow store already shows up as lag, and the batch deadline keeps the worker in the group.
- **What it would add:** pausing the owned partitions during a long store backoff, instead of rewinding and fetching again, and an explicit test that memory stays flat with a throttled Mongo test double. It is needed only if H2 moves to a pipelined design.
- **Check if done:** whether a paused partition stays paused after a rebalance (librdkafka resets it on reassignment; to verify).
- **What it teaches:** backpressure as a deliberate choice; lag as the visible signal.

## 5. Order, sizes and the minimum useful cut

| Order | Step | Size | Cumulative (rough) | Ends a cut? |
|---|---|---|---|---|
| 1 | H1 Mongo store setup (**Implemented** 2026-12-17) | S | ½ day | |
| 2 | H2 batched history writes (**Implemented** 2026-12-17) | M | 1½ days | |
| 3 | H3 dedupe | S | 2 days | |
| 4 | H4 DLQ + classification | M | 3 days | **Cut A: history, dedupe, DLQ** |
| 5 | H5 STALE/OFFLINE in Redis (**Implemented** 2026-12-23) | M | 4 days | **Cut B: + visible OFFLINE** |
| 6 | H6 lifecycle events | M | 5 days | |
| 7 | H7 backend consumer + endpoint | M/L | 6½ days | Phase 2 exit criteria met |
| 8 | H8 DLQ replay CLI | S | 7 days | |
| — | H9 pause/resume | M | (+1 day) | optional |

**Recommended minimum useful cut: B (H1–H5, about 4 days).** It covers the reliability core (history, dedupe, DLQ) and the one visible result (an OFFLINE robot in red). H6–H8 make the lifecycle history durable and add the replay tool.

**Alternative order** (if the owner wants the visible result first, as in kubernetes-plan.md): H5 first (about 1 day, it needs nothing from H1–H4), then H1–H4, H6–H8. Whichever is chosen, the other document is updated so the two do not disagree (D10).

## 6. Dependencies (each one to verify against official docs before it is added)

| Package | Where | Version | Why | To verify |
|---|---|---|---|---|
| `pymongo` | telemetry worker | `4.20.3`, already in `uv.lock` (fleet agent), so nothing new to download | the history writes (H2) and the setup command (H1) | `AsyncMongoClient` status and API in 4.20 (it replaces Motor, which is not proposed); `insert_many(ordered=False)` partial-failure behaviour on a time-series collection; the time-series options in MongoDB 8.0 (`timeseries`, `expireAfterSeconds`, secondary indexes on a non-time field, whether unique indexes are supported; assumed **not**, so dedupe stays in Redis) |
| `@confluentinc/kafka-javascript` | backend | `1.11.1` (ADR-0013 spike version; check for a newer patch) | the lifecycle consumer (H7) | runs in a Linux container (the ADR-0013 gap); prebuilt binary in the backend image; manual commit and rebalance callbacks in its KafkaJS-compatible API |
| `confluent-kafka` | worker | `2.16.2`, already a dependency | the DLQ and lifecycle producer (H4, H6) and the lag gate (H5) | whether `AIOConsumer` exposes `position` and `get_watermark_offsets` (else run them on the wrapped consumer, or use the poll fallback of H5); pause state across a rebalance (H9) |
| `testcontainers` (Python) | worker tests | already used | MongoDB in integration tests | reuse the fleet agent's generic `mongo:8.0.40` container pattern |

No other new dependency is planned. `uuid.uuid5` (H6) is in the standard library.

## 7. Files and directories (summary)

| Area | New | Changed |
|---|---|---|
| `apps/telemetry-worker` | `mongo_setup.py`, `mongo_store.py`, `dlq_producer.py`, `liveness.py`, `lifecycle_producer.py` (or merged with the DLQ producer), `dlq_replay.py`, their tests | `application.py`, `redis_store.py`, `kafka_consumer.py`, `config.py`, `__main__.py`, `pyproject.toml`, README |
| `apps/backend` | `infrastructure/kafka/*`, lifecycle consumer, repository, controller, DTOs, Prisma migration, tests | `package.json`, `schema.prisma`, `fleet` module, README |
| `infrastructure/compose` | — | `compose.yaml` (`kafka-init` topics, `mongo` comment), `smoke.sh` |
| `infrastructure/helm/robofleet` | `templates/jobs/telemetry-mongo-db.yaml` | `values.yaml` (topics, worker and backend settings), worker and backend ConfigMaps, worker Deployment (`Recreate`, secret), NetworkPolicies (`apps`, `stores`, `jobs`), `scripts/k8s-secrets.mjs`, Helm README |
| `packages/event-contracts` | — | **No schema change planned.** If one turns out to be needed (for example a field in `live.v1`), fixtures and `gen/` are updated in the same PR (ADR-0005) |
| Docs | ADR-0022 (liveness monitor) | ADR-0006 (D4), ADR-0012 (D8), ADR-0013 (Linux result), event-architecture.md, data-architecture.md, asyncapi.yaml, backlog.md, implementation-roadmap.md, kubernetes-plan.md (D10), `.env.example` |

## 8. Trade-offs of the whole phase

| Choice | What it solves | Alternative | Operational cost |
|---|---|---|---|
| At-least-once, idempotent consumers | Redelivery after crashes and rebalances | Kafka transactions (cover Kafka → Kafka only, not Mongo or Redis) | Dedupe keys, rare documented history duplicates |
| Dedupe in Redis with a TTL | History duplicates on redelivery | `_id = event_id` in a regular collection (exact, but no time-series) | 15 min window; lost on a Redis restart; memory grows with the rate |
| Poll batch = write batch | Batching with no extra buffer, bounded memory | Pipelined buffer with watermarks and pause/resume | Lower peak throughput (measured later, Phase 8) |
| Halt on outages, DLQ only for bad records | A store outage does not empty the stream into the DLQ | ADR-0006's current "DLQ after the retries" | A pod restart loop during long outages (visible, and the right signal) |
| Monitor inside the worker | One writer of `live:v1`, one read of the stream | A separate liveness service | Cannot scale apart; one instance until per-partition watermarks exist |
| Deterministic lifecycle ids, produce then compare-and-set | Safe re-emission without an outbox | Outbox (needs a DB in the worker) | The episode key in Redis; consumers still must be idempotent |
| `Recreate` for the worker | No two monitors at once | Rolling update + per-partition ownership only | A few seconds with no ingestion during a deploy (lag) |

## 9. Risks

| Risk | Mitigation |
|---|---|
| The TTL deletes simulated documents at once | D3: `ingested_at` as the time field; an integration test reads the documents after the TTL monitor's first pass |
| The batching refactor breaks the commit invariant | Unit tests with fakes for every path (revoke, lost, SIGTERM, deadline rewind, partial failure) before the integration tests |
| Flapping after a restart or rebalance | Lag gate, owned-partition rule, `Recreate`; E6 is a hard acceptance test |
| The whole fleet goes OFFLINE after a **simulator** restart (its clock goes back to 2026-01-01) | The watermark resets on a newer boot epoch (H5); E6b is a hard acceptance test |
| A fast test run (`--real-time-factor 0`) ends and the wall-clock fallback marks every robot OFFLINE | The fallback delay is configurable and set long in the scenario tests; the fallback has its own unit test |
| The Node client fails in Linux | Checked first in H7, before any other backend work; the fallback in ADR-0013 is KafkaJS |
| The worker's memory limit is too small with the Mongo client | Re-measure in H2 and adjust the requests and limits in `values.yaml` |
| NetworkPolicy mistakes hidden by kind | The K6 static check is re-run in every step; real enforcement waits for a cluster that supports it |
| Owner time | Cut B is a complete, demonstrable result; H6–H9 are independent PRs |

## 10. Estimate

About **7 days** for H1–H8, plus 1 day if H9 is done. Cut A ≈ 3 days, cut B ≈ 4 days. These are guesses, to be compared with the real time spent at the end of each step.

## 11. Interview notes

**What to understand:**
- **Ordering:** Kafka orders only within a partition. The key is `robot_id` on both `robot.telemetry.v1` and `robot.lifecycle.v1`, so one robot's events stay in order; there is no order across robots, and none is needed.
- **Delivery:** at-least-once everywhere. Idempotency lives in three places:
  - the Redis `(boot_epoch, sequence)` guard for the live state;
  - the Redis `dedupe:v1:{event_id}` key, set after the Mongo flush, for the history;
  - the Postgres primary key on `event_id`, in the same transaction as the insert, for lifecycle rows.
- **Commit after side effects:** an offset is committed only when every effect of its record is durable. Batching moves that point; it does not remove it.
- **Mark last:** the order of "write" and "mark as done" decides between losing data and duplicating it. Duplicates are the recoverable side.
- **DLQ discipline:** a DLQ is for records that will never succeed as they are. An outage is not one of those.
- **Event time:** liveness is judged on the stream's own clock (the watermark), so a replayed backlog never looks like an outage. The wall clock is used only as elapsed monotonic time once the consumer has caught up.
- **No exactly-once claim:** deterministic ids make duplicates recognisable; the consumers make them harmless.

**Likely questions:**
- *Why not Kafka transactions for exactly-once?* They cover Kafka → Kafka only; Mongo and Redis sit outside them (ADR-0006).
- *What happens if the worker crashes between the Mongo insert and the commit?* The batch is redelivered. Records already marked in Redis are skipped; a record inserted but not yet marked gives one duplicate document. That is accepted and documented.
- *Why not set the dedupe key first?* A crash after the mark and before the insert would lose that history document for good.
- *Why does a Redis outage not go to the DLQ?* The record is fine; the environment is not. Halting keeps order and offsets; restarting resumes.
- *How do you avoid the whole fleet going OFFLINE after a restart?* Event-time watermark plus a lag gate: no transition until the backlog is consumed.
- *What if all robots on a partition go silent?* The watermark stops; once lag is about 0, monotonic elapsed time stands in for it.
- *Isn't Redis + Kafka a dual write in the monitor?* Yes, so the event is produced first, with a deterministic id, and the Redis state is set after the delivery report. A crash re-emits the same id, and the consumer's primary key absorbs it.
- *Why is `robot.registered` not published?* It is a business event from Postgres; publishing it safely needs the transactional outbox, planned for Phase 4.
- *Why `Recreate` and not a rolling update for the worker?* Two overlapping monitors could judge the same robot. A few seconds of lag is cheaper than a false OFFLINE.
- *How would you scale the worker?* Per-partition watermarks first, then more replicas up to the partition count (3 locally, 12 targeted).

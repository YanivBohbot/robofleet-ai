# Backlog: Phases 1–3 (MVP)

> **Status:** Proposed (Phase 0), 2026-12-06. Stories reference [functional requirements](../product/functional-requirements.md). Each story is a vertical slice with testable acceptance criteria. Size: S ≤ ½ day, M ≈ 1 day, L ≈ 2–3 days (rough estimates).

## Phase 1: Foundation

Stories are named by the feature they deliver; the ID is a secondary reference. Branches and pull requests use the feature name, never the ID: `feat/robot-registry`, `feat: robot registry` (ADR-0015).

| ID | Story | Size | Acceptance criteria | Refs |
|---|---|---|---|---|
| P1-01 | **Spike: Kafka clients** in Node and Python | M | Produce/consume with idempotence, manual commit, pause/resume and graceful close on the Windows host and in a Linux container; ADR-0013 updated with the results | ADR-0013 |
| P1-02 | Monorepo scaffold (pnpm + uv workspaces, Python 3.12 pin, lint/format configs, root scripts) | S | `pnpm -r lint` and `uv run ruff check` run on empty packages; `.python-version` = 3.12 | ADR-0001 |
| P1-03 | Compose infra profile: Postgres, Kafka KRaft, Redis, with healthchecks, memory caps and 127.0.0.1 ports; topic-creation script | M | `docker compose --profile infra up` is healthy in under 60 s; topics exist with the configured partitions and retention; total RAM under 2.5 GB (measured) | ADR-0004 |
| P1-04 | Contracts codegen: TS types and Pydantic models generated from the schemas; fixture tests in Jest **and** pytest | M | Both suites pass on 7 valid / 8 invalid fixtures; CI fails on stale generated code. **Implemented** (slice 2b): 10 valid / 18 invalid fixtures, including the `live:v1` read model; the generated Pydantic models are tested too | ADR-0005 |
| P1-05 | Backend skeleton: config validation, structured logging, correlation-ID middleware, problem-details errors, `/health/*` | M | Starting with a missing env var fails fast; every log line has `correlation_id`; health endpoints respond. **Implemented** (2026-12-07): exit code 1 with one JSON line naming the variables (no values); `correlation_id` on every line written while a request is handled (startup and shutdown lines have none, since no request exists); `/health/live` and `/health/ready` (PostgreSQL + Redis, 1 s timeout each, 503 problem details when one is down); module boundaries enforced by ESLint | ADR-0012 |
| P1-06 | **User login and roles** (auth module): seeded users per role, login, JWT, RolesGuard, throttling | M | Unit + e2e: OBSERVER gets 403 on POST /robots; a bad password returns 401; the 6th login in 1 min returns 429. **Implemented** (2026-12-07): all three proven by the e2e suite (`POST /robots` is a test-only route until P1-07). Also proven: an unknown email gets the same 401 as a wrong password; a route without `@Roles` is denied (fail closed); startup refuses the published example `JWT_SECRET` unless `NODE_ENV=development`; Prisma `identity` schema migrated and seeded (idempotent) against PostgreSQL 18.7 in Testcontainers | FR-SEC-01/02, ADR-0011 |
| P1-07 | **Robot registry** (fleet module): Robot aggregate, Prisma `fleet` schema, register (idempotent by serial), list/get | M | Re-registering the same serial returns 200 with the same id; conflicting attributes return 409; matches openapi.yaml. **Implemented** (2026-12-07): all three proven by the e2e and Testcontainers suites. `robot_id` = `rbt-` + lowercase serial, so the 5 simulator robots get the scenario ids `rbt-sim-amr-000N`. A case-variant serial is a 409. Two concurrent POSTs of a new serial give one 201 and one 200, never a 500. Keyset pagination with an opaque cursor. OBSERVER gets 403 on the real `POST /robots`. Validation errors are `{ field, message }` (openapi `Problem`). No `robot.registered` event yet (outbox: Phase 4) | FR-FLT-01/02 |
| P1-08 | Simulator core: SimClock, scenario YAML, seeded robots, unicycle + battery + thermal models, `InMemorySink` | L | **Determinism test:** two runs with seed 42 give a byte-identical event sequence; every emitted event validates against its schema. **Implemented** (2026-12-07): golden hash, JSON Schema + Pydantic validation of all 2,610 events, exact network-drop and sensor-fault windows | FR-TEL-01/03/04, ADR-0009 |
| P1-09 | **Simulator connected to the platform**: simulator → backend registration + `KafkaSink` | S | 5 robots registered at startup (idempotent restart); telemetry visible on `robot.telemetry.v1` | FR-FLT-01 |
| P1-10 | **Telemetry worker** v1: consume, validate, update the `live:v1` hash with the sequence guard, heartbeat-file health, graceful shutdown | M | Unit tests for the validation and sequence guard; SIGTERM flushes and commits. **Implemented** (2026-12-08), `services/telemetry-worker`: unit tests for validation (bad JSON, wrong MAJOR, schema-invalid, unknown event type, non-finite numbers, all invalid contract fixtures) and the sequence guard; the produced hash validates against `live.v1`. Testcontainers (Kafka 4.4.0, Redis 8.12) prove the Lua guard (also past 2^53), events landing in Redis, an older replay changing nothing, resume from the committed offset, and redelivered uncommitted records turning stale. The real process stopped with CTRL_BREAK (Windows) commits and exits 0; the SIGTERM branch of that test runs on Linux and has not run yet. Invalid records are logged and skipped (no DLQ until Phase 2) | FR-FLT-03 |
| P1-11 | **Live robot state API** (live-state module): `GET /robots/live`, `GET /robots/{id}/live` reading the Redis read model | S | Values change between two calls while the simulator runs | FR-FLT-03, ADR-0007 |
| P1-12 | CI (GitHub Actions): lint, type-check, unit and contract tests for TS and Python, filtered by path | M | Workflow green on a PR (run once you approve a push) | NFR-MAINT |

## Phase 2: Event hardening

| ID | Story | Size | Acceptance criteria | Refs |
|---|---|---|---|---|
| P2-01 | MongoDB in compose + time-series collection with TTL + index (verify the features against the docs) | S | Collection created by an idempotent init; TTL configured | FR-TEL-05 |
| P2-02 | Worker: batched history writes (500 docs / 200 ms) | M | Integration test (Testcontainers): N events in → N documents | FR-TEL-05 |
| P2-03 | Worker: Redis dedupe by `event_id` | S | Replaying the same batch twice → no duplicate live update; dedupe metric incremented | FR-TEL-06, ADR-0006 |
| P2-04 | Worker: error classification, DLQ with headers, exponential backoff with jitter | M | A poison record goes to the DLQ and the next record is processed; a transient Redis outage is retried | FR-TEL-02 |
| P2-05 | Worker: pause/resume backpressure | M | With Mongo throttled (test double), the partitions pause; memory stays bounded | ADR-0006 |
| P2-06 | Liveness monitor (event-time watermark, lag gate) → `robot.connected/disconnected/status.changed` | L | The `network_drop` scenario gives exactly 1 disconnected and 1 connected event; **a worker restart gives 0 flaps** | FR-FLT-04, ADR-0012 |
| P2-09 | **Sequence reset after a producer restart** (gap found in the P1-10 review). The `sequence` counter restarts at 0 on each simulator run, and a real robot can do the same on a reboot. The `live:v1` guard then refuses that producer's events until the counter passes the stored `last_sequence`, so the live state freezes. Today the worker only logs it: `stale sequence with a newer event time` at INFO. Proposed fix: a producer **boot epoch** in the telemetry and heartbeat payloads (a MINOR contract change), and an `(epoch, sequence)` guard in the Lua script, where a newer epoch wins. **Needs an ADR** before the contract change | M | Restarting the simulator mid-run updates the live state at once; an old-epoch replay is still refused; fixtures and `gen/` updated | ADR-0004, ADR-0006, ADR-0007 |
| P2-07 | Backend lifecycle consumer (`fleet-lifecycle`) + history endpoint | M | Duplicate events give one row; `GET /robots/{id}/lifecycle-events` matches openapi.yaml | FR-FLT-05 |
| P2-08 | DLQ replay CLI | S | A replayed record keeps its `event_id` and is processed once | ADR-0006 |

## Phase 3: Dashboard (MVP)

| ID | Story | Size | Acceptance criteria | Refs |
|---|---|---|---|---|
| P3-01 | Realtime gateway: JWT handshake, broadcast consumer group, conflation 2–5 Hz, rooms | L | At most 5 msgs/s per robot; unauthenticated connection refused; lifecycle events pushed immediately | FR-RT-01, ADR-0010 |
| P3-02 | Frontend scaffold: Vite + React + TS strict, routing, login, TanStack Query, Zustand live store | M | Login flow works; token kept in memory (not localStorage); type-check passes | FR-RT-02 |
| P3-03 | Fleet overview table (status, battery, connectivity badges) | M | Updates live; OFFLINE robot visibly flagged within the SLO | FR-RT-02 |
| P3-04 | Robot detail page + live sensor charts | M | Charts show the last 60 s; nulls for faulted sensors are shown as gaps, never zeros | FR-RT-02, FR-TEL-04 |
| P3-05 | 2D warehouse map (SVG, `map` frame → screen transform) | M | Robot icons move and rotate according to `yaw_rad` | FR-RT-02 |
| P3-06 | E2E: all 13 MVP steps (compose up → simulator → disconnect/recover → UI assertions via Playwright) | L | `pnpm test:e2e` passes locally; the output is recorded in the phase report | PRD §6 |

## Icebox (later phases)

Missions, control leases, teleop, the safety controller and incidents (P4) · extraction and OIDC (P5) · ROS 2 / Gazebo / WebRTC (P6) · AI agents, RAG, MCP (P7) · observability, load tests, AWS (P8).

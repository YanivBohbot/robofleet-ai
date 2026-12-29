# Testing Strategy

> **Status:** Partly implemented. Contract suites, the simulator golden run and the backend unit, e2e and integration suites exist (§1, §2). Five Playwright tests run by hand against the running stack ([frontend README](../../apps/frontend/README.md)); one sends a robot on a mission, stops it, resets it and cancels a mission, and one drives a robot by hand (run on 2026-12-29). The rest is Proposed. Last updated 2026-12-29.
> **Rule:** a test result is reported only after the test was actually run, with its real output.

## 1. Test pyramid

```mermaid
flowchart BT
  U["Unit (most)<br/>Jest · pytest<br/>domain logic, state machines, simulator models"] --> C["Contract<br/>shared JSON fixtures in TS + Python<br/>OpenAPI/AsyncAPI lint"]
  C --> I["Integration<br/>Testcontainers: Kafka, Postgres, Redis, Mongo<br/>consumer idempotency, DLQ, liveness"]
  I --> E["End-to-end (few)<br/>compose + simulator + Playwright<br/>the 13 MVP steps"]
  E --> P["Performance / resilience (Phase 8)<br/>k6 + simulator load, failure injection"]
```

| Level | Tools | Scope | Runs |
|---|---|---|---|
| Unit | Jest (TS), pytest (+ pytest-asyncio) | Pure logic: aggregates, state machines, guards, conflation, kinematics, battery model, retry classification | every commit, CI |
| Contract | ajv (Jest), Pydantic/jsonschema (pytest); Redocly + AsyncAPI CLI (lint) | Every schema against `examples/valid` and `examples/invalid` in both languages; generated code up to date | every commit, CI |
| Integration | Testcontainers (Node + Python) | Real Kafka/Postgres/Redis/Mongo: idempotent replay, DLQ, pause/resume, watermark liveness, Prisma repositories | CI (Linux runner) + local with Docker |
| E2E | Playwright, compose `app` profile, simulator scenario | The 13 MVP steps (PRD §6) | before a phase closes; nightly in CI (Phase 3+) |
| Performance | k6 (HTTP/WS), simulator in load mode | L1 1,000 ev/s, L2 10,000 ev/s; p50/p95/p99, lag, resources | Phase 8, results under `docs/testing/benchmarks/` |
| Resilience | compose kill/restart, `tc`-style network faults (in containers) | Worker restart (no flaps), broker restart, Mongo slowness, teleop with the backend killed (watchdog) | Phases 2, 4, 8 |

### Backend (implemented: skeleton P1-05, login and roles P1-06, robot registry P1-07)

| Suite | Command | Needs | What it covers |
|---|---|---|---|
| Unit (`src/**/*.spec.ts`) | `pnpm --filter @robofleet/backend test` (also part of `pnpm verify`) | nothing | Environment validation (defaults, conversion, every invalid case, no secret in messages), correlation-id rules, login and guards, validation `errors` flattening; fleet: robot_id derivation, attribute comparison (set semantics, null/omitted, case-sensitive serial), cursor codec, register/list/get use cases with an in-memory repository (including the lost-insert race → 200 or 409) |
| E2E in-process (`test/*.e2e-spec.ts`) | same command | nothing: PostgreSQL, Redis and the repositories are replaced by fakes (`test/fakes`) | The real `AppModule` + `configureApp`: health live/ready/503/timeout, correlation id echo and log lines, RFC 9457 errors (404, 400 with `errors: [{ field, message }]`, 500 without internals), credential redaction, login/401/403/429, the public-route inventory, and every `/api/v1/robots` status (201 + Location, 200, 409, 400, 401, 403, 404) with keyset pagination |
| Integration (`test/*.int-spec.ts`) | `pnpm --filter @robofleet/backend test:int` (CI step "Backend integration tests") | Docker | The **built** `dist/main.js` as a child process against real PostgreSQL 18.7 and Redis 8.12 containers: committed migrations (`identity` + `fleet`) with a drift check, idempotent seed, login with seeded users, robot registry over HTTP (the 5 simulator robots get `rbt-sim-amr-000N`, re-registration 200, case-variant 409, concurrent duplicate POSTs → one 201 + one 200, keyset pages, OBSERVER 403), the Prisma robot repository's unique-violation mapping, readiness, JSON-only stdout, Redis loss → 503 while the process stays alive, SIGTERM shutdown (Linux only), fail-fast exit code 1 |

### Simulator (implemented: core P1-08, simulator connected to the platform P1-09)

| Suite | Command | Needs | What it covers |
|---|---|---|---|
| Unit | `uv run pytest` (also part of `pnpm verify`) | nothing | Determinism golden hash, models, CLI; `KafkaSink` with a fake producer (key, headers, `BufferError` retry, delivery-error accounting, flush failure); registration with `httpx.MockTransport` (201, 200, 409 stop, robot_id mismatch, 5xx/429 retry, single login, no secret in logs) |
| Integration (`@pytest.mark.integration`) | `uv run pytest -m integration` (CI step "Python integration tests") | Docker | `KafkaSink` against a real `apache/kafka:4.4.0` (single-node KRaft, generic `DockerContainer`: testcontainers' `KafkaContainer` only supports Confluent images): count, keys, headers and byte-identical values read back |

The `integration` marker is excluded by default (`addopts = -m 'not integration'`), so `pnpm verify` works without Docker.

Jest runs with `node --experimental-vm-modules` because NestJS 12 is ESM-only ([ADR-0014](../architecture/adr/0014-toolchain-version-pins.md)).

## 2. Determinism (simulation tests)

- Every simulator test uses a fixed seed and `SimClock` with `real_time_factor = 0` (as fast as possible). No `sleep`, no wall clock. The one exception is the clock's own pacing test, which checks a lower bound on elapsed real time and never the simulated values.
- **Golden-run test (implemented, P1-08):** seed 42 plus the `warehouse-1.yaml` scenario, 180 simulated seconds, must give the same event sequence hash as the recorded golden hash, on Windows and on the Linux CI runner. Changing a model on purpose means updating the golden file in the same PR, with a reason.
- Failure scenarios (network drop, sensor fault) assert exact event-time timestamps for the disconnect and recovery.

## 3. Key test cases per guarantee

| Guarantee | Test |
|---|---|
| Idempotent consumption | Publish the same 100 events twice → lifecycle rows = 50 unique; live state unchanged by the replay |
| Poison isolation | Invalid record at offset n → it appears in the DLQ, and the record at n+1 is processed |
| No fleet-wide flap | Stop the worker 60 s while the simulator runs → restart → 0 disconnected events |
| Disconnect detection | `network_drop` 30 s → exactly one `robot.disconnected` within the timeout + 2 s (event time) and one `robot.connected` |
| Ordering safeguard | Deliver sequence 10 after sequence 11 → live state keeps 11 |
| RBAC | Role × endpoint matrix test (table-driven) |
| Safety (P4) | Kill the backend and Kafka mid-teleop → robot speed is 0 within the watchdog period; expired, replayed and lease-less commands are rejected |

## 4. Test data and environments

- **Seeds and scenarios** live in `robotics/python-simulator/scenarios/` and are versioned.
- **Testcontainers on Windows** needs Docker Desktop running. **CI on Linux** is the reference environment.
- **No shared databases between tests.** Each test gets its own containers per suite, or unique topic and database names.

## 5. Quality gates (Definition of Done, from CLAUDE.md)

Lint and type-check are clean. Unit and contract tests pass. Integration tests pass for touched adapters. The real command output is reported. Docs are updated.

## 6. Phase 0 check (actually run, 2026-12-06)

A throwaway script using the preinstalled `jsonschema` 4.26 validated the schemas (draft 2020-12 meta-schema) and the fixtures. The result: **7/7 valid fixtures accepted, 8/8 invalid fixtures rejected** for the expected reasons. In Phase 1 the check moves into the Jest and pytest suites (backlog P1-04).

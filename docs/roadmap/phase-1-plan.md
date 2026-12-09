# Phase 1 Plan: Foundation (thin telemetry path)

> **Status:** Approved by the owner on 2026-12-06, with CI/CD brought forward ([ADR-0015](../architecture/adr/0015-ci-cd-and-delivery-workflow.md)). Nothing is implemented yet. No dependency has been installed.
> **Update 2026-12-09: scope cut (owner decision, see the [roadmap](implementation-roadmap.md)).** Slice 4 shrinks to a demo launch script and a README. The Dockerfiles, the compose `app` profile, the `stack-smoke` CI job, `cd.yml` with GHCR, and release-please are cut. So E8 is not met, and E3 was checked by a manual run instead of a CI job. E7 (a deliberately red PR shown to be blocked) is still to be shown.
> Scope source: [implementation roadmap](implementation-roadmap.md) Phase 1 and [backlog](backlog.md) P1-01 to P1-12. Decisions it implements: ADR-0001 to ADR-0007, ADR-0009, ADR-0011 to ADR-0013, ADR-0015.

## 1. Objective

One thin, real, tested path from simulated robots to an API. It has these steps:
- Five seeded robots register with the backend.
- They publish telemetry and heartbeats to Kafka.
- A Python worker keeps the latest state of each robot in Redis.
- NestJS serves that state over an authenticated REST API.

Everything is contract-validated in both languages and covered by unit, contract and integration tests that were actually run.

**Exit criteria** (from the roadmap, made measurable):

| # | Criterion | How it is verified |
|---|---|---|
| E1 | `docker compose --profile infra up` is healthy in under 60 s, and the infra uses under 2.5 GB of RAM | `docker compose ps` plus `docker stats`, run and the output reported |
| E2 | 5 robots are registered, and a simulator restart creates no duplicates | Integration test plus a manual run |
| E3 | `GET /api/v1/robots/live` returns changing values while the simulator runs | Scripted smoke test that compares two calls 2 s apart |
| E4 | Two simulator runs with seed 42 produce a byte-identical event sequence | `pytest` determinism test (`InMemorySink`) |
| E5 | Every valid fixture is accepted and every invalid fixture is rejected, in **both** Jest and pytest | Contract test suites |
| E6 | Every infrastructure adapter has a Testcontainers integration test | `pnpm test:int`, `uv run pytest -m integration` |
| E7 | Every slice after the scaffold lands through a PR whose `ci-ok` check is green; `main` is protected so a red PR can't be merged | GitHub Actions run links, plus one deliberately failing PR shown to be blocked |
| E8 | Merging to `main` publishes the backend, worker and simulator images to GHCR and keeps a release PR open | `cd.yml` run, GHCR package page |

## 2. Decisions this plan needs from you

| # | Decision | Recommendation | Why it matters |
|---|---|---|---|
| D1 | **Testcontainers in Phase 1.** CLAUDE.md requires integration tests for every infrastructure adapter, but the backlog put Testcontainers in Phase 2. | **Bring them forward** for the 5 adapters Phase 1 builds: Prisma repository, Redis reader (TS), Redis writer (Py), KafkaSink, Kafka consumer. | It keeps the Definition of Done honest. The cost is about 1 extra day plus Docker RAM during tests. |
| D2 | **Who publishes `robot.registered`?** It is a Postgres-backed business event, and publishing it straight from the backend is the dual write that A4 defers to the outbox. | **Phase 1 does not publish it.** The backend has no Kafka client in Phase 1. The Phase 2 plan decides whether to bring a minimal outbox forward from Phase 4 (my recommendation), since `robot.lifecycle.v1` starts in Phase 2. | It avoids a silent dual write. Nothing in Phase 1 consumes this event. |
| D3 | **Generated contract code: commit it or not?** `gen/` is currently gitignored, but ADR-0005 says "CI fails on stale generated code", which only makes sense if the code is committed. | **Commit the generated code** and remove `gen/` from `.gitignore`. CI regenerates it and runs `git diff --exit-code`. | Contract changes become visible in PR diffs, and consumers build without the generator installed. This is a correction to Phase 0 docs, not a new decision. |
| D4 | **TypeScript 6.0, not 7.0.** The npm `latest` tag is TS 7.0.2, the native Go port. But ts-jest requires `<7`, typescript-eslint requires `<6.1`, and `@nestjs/cli` bundles `~6.0.2`. | Pin **`typescript@6.0.3`** and record it in a short **ADR-0014 (toolchain pins)**. Revisit when the ecosystem supports TS 7. | Following the `latest` tag would break the test and lint toolchain. |
| D5 | **Prisma 7.10.1, not the `latest` tag.** npm `latest` currently points at **`8.0.0-rc.40`**, a release candidate. | Pin `prisma`, `@prisma/client` and `@prisma/adapter-pg` to **exactly `7.10.1`** (ADR-0014). | A plain `pnpm add prisma` would install an RC. |

| D6 | **CI/CD from the start** (owner request) | **Decided** (ADR-0015): public repo; trunk-based branches with squash-merged PRs that **the owner merges**; `main` ruleset requiring the `ci-ok` check; lefthook local hooks; CI (lint, types, unit, contract, codegen drift, Testcontainers, full-stack smoke, security); CD (images to GHCR, release-please) | "Continuous development without breaking `main`" needs an automatic gate on every change, not just local test runs |

**Approved 2026-12-06:** D1, D3, D4, D5, D6 and the dependency list. D2 is a Phase 2 decision, only flagged here.

## 3. Prerequisites

| Item | State (checked 2026-12-06) | Action |
|---|---|---|
| Docker Desktop | **Running**: engine 29.9.3, 8 GB and 8 CPUs given to the VM | none |
| Node 24.14 / pnpm 12.23 | OK (Node ABI 137) | none |
| Python 3.12 | Installed on the host; uv will pin it | none |
| uv 0.7.19 (July 2025) | Old but supports workspaces and `.python-version` | **Optional:** `uv self update` (your action). P1-02 verifies the workspace on the current version either way |
| Public GitHub repo | none yet; `gh` is logged in with `repo` + `workflow` scopes | Created at checkpoint 2 with `gh repo create --public`, after your explicit go |
| Git author email | Phase 0 commit uses a personal address, which a public repo would expose | **Recommended:** switch to your GitHub noreply address and amend the single, still unpushed commit before the first push (your go needed) |

## 4. Work order (vertical slices, with user checkpoints)

```mermaid
flowchart LR
  S1[P1-01 spike] --> C1{{checkpoint 1}}
  C1 --> S2[P1-02 scaffold + hooks] --> S2b[P1-12a CI + repo + ruleset] --> C2{{checkpoint 2: first PR}}
  C2 --> S3[P1-03 compose] --> S4[P1-04 contracts codegen]
  S4 --> S5[P1-08 simulator core] --> S6[P1-05/06/07 backend]
  S6 --> S7[P1-09 sim registration + KafkaSink] --> S8[P1-10 worker] --> S9[P1-11 live-state API]
  S9 --> S10[P1-12b Dockerfiles, stack smoke, CD + docs] --> C4{{checkpoint 4: phase report}}
```

At each checkpoint I stop and report the real test output.

**From checkpoint 2 on, every slice is a pull request** (ADR-0015):
1. I work on a short-lived branch.
2. I ask your OK, then commit (no AI attribution), push and open the PR. Its title follows Conventional Commits.
3. CI runs.
4. You review and merge.
5. I start the next slice from the updated `main`.

A red `ci-ok` blocks the merge.

### Slice 1: P1-01 spike, Kafka clients (ADR-0013), plus Prisma and codegen risks

The spike runs in the session scratchpad, **outside the repo**. Its findings go into ADR-0013 (and ADR-0014). It checks:

| Check | Already known | Still to prove |
|---|---|---|
| `@confluentinc/kafka-javascript` 1.11.1 on Windows | A prebuilt binary exists for `node-v137-win32-x64` | Idempotent producer, manual commit, pause/resume, graceful disconnect |
| `confluent-kafka` 2.16.2 (Python) | A `cp312 win_amd64` wheel exists. `confluent_kafka.aio` (`AIOProducer`/`AIOConsumer`) has been non-experimental since 2.13.0 | `AIOConsumer` manual commit and **pause/resume** (needed in Phase 2), clean close. Fallback: the sync `Consumer` in a dedicated thread |
| Prisma 7 + NestJS | Driver adapter (`@prisma/adapter-pg`) and `prisma.config.ts` are required in v7 | The new `prisma-client` generator's module output works with Nest's CommonJS build; `multiSchema` (`fleet` + `identity`) works |
| Codegen on the real schemas | none | `json-schema-to-typescript` and `datamodel-code-generator` handle `allOf` + `$ref`, `const`, nullable fields and patterns. Generated Pydantic models reject all 8 invalid fixtures |

If a generator fails, the fallback is a thin hand-written model layer, still checked against the same fixtures.

**Checkpoint 1:** I report the spike results and the ADR-0013/0014 updates. If a client choice changes, it gets a new ADR that supersedes the old one.

**Result (done 2026-12-06):** every check passed, and no client choice changed. Details are in [ADR-0013 §Spike results](../architecture/adr/0013-kafka-clients-and-broker.md#spike-results-2026-12-06-measured) and [ADR-0014](../architecture/adr/0014-toolchain-version-pins.md).
- **Kafka:** both clients install without a compiler and pass idempotence, manual commit, redelivery of uncommitted records, pause/resume and close.
- **Prisma 7.10.1 + NestJS 12 + TS 6.0.3:** works with `moduleFormat = "cjs"` and `importFileExtension = "js"`. Multiple schemas work.
- **Codegen:**
  - Pydantic: 15/15 fixtures, with `--type-mappings "string+date-time=string"`. Without that mapping it is 14/15, because the generator drops the `Z$` pattern on datetimes.
  - Ajv 2020: 15/15.
  - TS types: compile strictly, and a payload typo is rejected.
- **Not yet verified:** the Node client inside a Linux container (it moves to Phase 2 Linux CI).
- **Open item for Phase 3:** produce-to-consume latency, baseline p95 ≈ 320–400 ms.

### Slice 2a: P1-02 scaffold and P1-12a CI first (ADR-0015)

- **P1-02:** the scaffold (details below) plus `lefthook.yml`:
  - **pre-commit:** Prettier and ESLint on staged TS; `ruff format` and `ruff check` on staged Python.
  - **pre-push:** type-check plus unit tests.
- **P1-12a:**
  - `.github/workflows/ci.yml` with jobs filtered by path and an aggregate `ci-ok` job.
  - `codeql.yml`, `dependabot.yml` (npm, uv, github-actions, docker; weekly, grouped).
  - A PR template.
  - All actions SHA-pinned, each verified against its official repository. Least-privilege `permissions` on every workflow.
- **Repository:**
  1. `gh repo create` (public).
  2. Switch the author email to noreply, if you approve.
  3. Push `main`.
  4. Create a ruleset on `main`: PR required, `ci-ok` required, linear history, no force push.
  5. Enable secret scanning push protection.

**Checkpoint 2:** the first PR (scaffold + CI) is green and you merge it. I also open one deliberately failing test PR to show the ruleset blocks it, then close it.

### Slice 2b: P1-03 compose and P1-04 contracts

- **P1-02 scaffold details** (delivered in slice 2a):
  - `package.json` with root scripts: `verify`, `test`, `test:int`, `lint`, `gen:contracts`, `infra:up`, `infra:down`.
  - `pnpm-workspace.yaml`, a root `pyproject.toml` declaring the uv workspace, and `.python-version` = 3.12.
  - ESLint 10 flat config with `eslint-plugin-boundaries`, Prettier, ruff, and mypy strict.
  - `.env.example`, with every variable documented.
- **P1-03:** `infrastructure/compose/compose.yaml`, profile `infra`:
  - **Kafka** on `apache/kafka:4.3.2`, single-node KRaft. The listeners follow the official `docker/examples/.../single-node/plaintext` file, with two spike corrections:
    - **`PLAINTEXT_HOST://127.0.0.1:9092`, not `localhost`**, for apps running on the host. On Windows, `localhost` resolves to `::1` first and costs about 2 s per connection.
    - `PLAINTEXT://kafka:19092` for containers, with `hostname: kafka` set so the controller can reach itself. The heap is capped at 512 MB.
  - **Postgres** on `postgres:18.x`, a version Prisma 7 lists as supported.
  - **Redis** on `redis:8.6-alpine`.
  - All ports bind to `127.0.0.1`. Every service has a healthcheck and a memory cap.
  - A one-shot `kafka-init` service creates **only `robot.telemetry.v1`** (3 partitions, 24 h retention) with `--if-not-exists`. The other topics arrive with the phase that needs them.
- **P1-04:**
  - Generated TS types and Pydantic models, committed (D3). The generator options come from the spike:
    - `json-schema-to-typescript`: `additionalProperties: false`, so producers get strict types with no index signatures.
    - `datamodel-codegen`: `--output-model-type pydantic_v2.BaseModel --use-annotated --field-constraints --use-union-operator --type-mappings "string+date-time=string"`, plus an explicit `--formatters` setting.
  - **Schema fixes found by the spike:**
    - Add `"type": "object"` to the six event schemas, which Ajv's strict mode requires.
    - Tighten `Timestamp.pattern` from `Z$` to a full RFC 3339 UTC pattern, since Pydantic now checks it as a string.
    - Add an invalid fixture for a malformed date.
    - No producers exist yet, so this tightening is safe.
  - A Jest contract suite (Ajv 2020 + ajv-formats) and a pytest contract suite, both over all 15 fixtures.
  - A **new read-model contract**: `read-models/live.v1.schema.json` plus fixtures for the `live:v1:robot:{id}` hash. The worker tests check that the worker writes this shape, and the backend tests check that the backend can parse it. This makes the A2 exception contract-tested in both languages.
  - **Contract clarification:** telemetry and heartbeat share **one per-robot `sequence` counter**. The Redis sequence guard is only correct with a single monotonic counter per robot. This changes descriptions only; no fixture changes.

Done when the PR is green and merged: `pnpm verify` and the contract suites pass in CI, the infra is healthy, and RAM use is measured locally.

### Slice 3: simulator, backend, worker, API

- **P1-08 simulator core** (`robotics/python-simulator`):
  - SimClock (fixed step, real-time factor; a "fast" mode for tests).
  - A scenario YAML (`warehouse-1`, 5 robots, waypoint loops, seed).
  - Robot models: unicycle kinematics, battery drain and charging at a dock, first-order thermal.
  - One NumPy `Generator` (PCG64) per robot, seeded from the scenario seed and the robot index.
  - A `TelemetrySink` port, with an `InMemorySink` implementation.
  - **Determinism rules** (required for E4): `event_id` is a **UUIDv7 built from sim-time milliseconds plus seeded random bits** (no OS randomness, no UUID dependency). `occurred_at` comes from the SimClock epoch in the scenario. `correlation_id` and `producer.instance_id` are seeded or configured. JSON is serialized with sorted keys and compact separators. Floats are rounded to fixed precision, so a golden file also matches across Windows and Linux.
- **P1-05 backend skeleton** (`apps/backend`):
  - Config validated at startup with class-validator (fail fast). `nestjs-pino` JSON logs.
  - Correlation-ID middleware: it reads `x-correlation-id` or generates one, and every log line carries it.
  - RFC 9457 problem-details exception filter.
  - `@nestjs/terminus` `/health/live` and `/health/ready` (Postgres and Redis pings).
  - ESLint boundary rules between modules.
- **User login and roles (P1-06):**
  - Prisma `identity` schema and a seed script that creates one user per role, with passwords from the environment.
  - Login with `@node-rs/argon2`; HS256 JWT via `@nestjs/jwt`, 15 min.
  - Global auth guard plus `@Public()`, and a `RolesGuard`.
  - `@nestjs/throttler` on login.
  - Startup refuses default secrets outside `NODE_ENV=development`.
- **Robot registry (P1-07)** (Prisma settings per [ADR-0014](../architecture/adr/0014-toolchain-version-pins.md)):
  - `Robot` domain entity, a `RobotRepository` port and a Prisma adapter (`fleet` schema).
  - Registration is idempotent by serial: a new serial returns 201, the same serial with the same attributes returns 200 with the same id, and conflicting attributes return 409.
  - List and get, matching `openapi.yaml`.
- **Simulator connected to the platform (P1-09):**
  - The simulator logs in with a seeded **service account** (ADMIN role, ADR-0011) and registers its 5 robots at startup through `httpx`.
  - A `KafkaSink` built on the **classic `confluent_kafka.Producer`**, not `AIOProducer`, which adds about 100 ms to 2 s of buffering (spike). `produce()` doesn't block; a periodic `poll(0)` task serves the delivery callbacks; `flush()` on shutdown runs in an executor. Settings: `acks=all`, idempotence on, `robot_id` as the key.
- **Telemetry worker (P1-10)** (`services/telemetry-worker`, no HTTP):
  - **`AIOConsumer`** (spike: no latency overhead; `pause`, `resume` and `commit` work). Consumer group `telemetry-ingest`, with manual commit **after** the Redis writes.
  - Envelope and schema-version check, then Pydantic validation.
  - Redis update through a **Lua script**, so compare-and-set on `last_sequence` is atomic.
  - Heartbeat-file health signal and graceful shutdown.
  - **Phase 1 limitations, documented:**
    - An invalid record is logged with its error and skipped; the DLQ is Phase 2.
    - Connectivity is set to `ONLINE` on a heartbeat. STALE and OFFLINE detection is Phase 2.
    - On Windows, asyncio `add_signal_handler` is not supported. Shutdown uses `signal.signal` (SIGINT/SIGBREAK) there, and the SIGTERM test runs on Linux, in a container or CI.
- **Live robot state API (P1-11):**
  - `GET /api/v1/robots/live` and `GET /api/v1/robots/{id}/live` read `live:v1:*` **read-only**, through a `LiveStateReader` port and a Redis adapter.
  - Responses are parsed against the read-model contract.

Each story above is its own PR. Phase 1 is functionally done when the end-to-end smoke test (E2, E3) and all suites pass in CI, with the real output reported.

### Slice 4: Docker images and delivery (P1-12b) and docs

- **Dockerfiles** (multi-stage, non-root) for backend, telemetry-worker and simulator, plus a compose `app` profile.
- **`stack-smoke` CI job:**
  1. Bring up `infra` and `app` in CI.
  2. Wait for the healthchecks.
  3. Run the smoke script: login, 5 robots registered, live state changes.
  4. Tear down.
- **`cd.yml`:** on merge to `main`, build the images, scan them (fail on critical), push them to GHCR with provenance attestations.
- **`release-please`:** keeps a release PR open from Conventional Commits; merging it creates a semver tag, a GitHub Release with a changelog, and version-tagged images.
- **Docs:**
  - CLAUDE.md gets its "Commands" section, and README gets "Getting started".
  - Status banners move from Proposed to **Implemented** only where tests prove it.
  - Backlog stories are ticked.
  - Interview notes for the phase.

**Checkpoint 4:** the phase report. It covers measured RAM, test counts, what wasn't verified, and the Phase 2 inputs, including D2.

## 5. Dependencies to approve (versions checked on the registries, 2026-12-06)

Exact versions are pinned in the lockfiles at install. Peer ranges were checked: typescript-eslint requires TS `<6.1`, ts-jest requires TS `<7`, and every `@nestjs/*` package below accepts `@nestjs/common` 12.

**TypeScript, `apps/backend` (runtime)**

| Package | Version | Why |
|---|---|---|
| `@nestjs/core`, `@nestjs/common`, `@nestjs/platform-express` | 12.6.3 | Framework (ADR-0002) |
| `@nestjs/config` | 12.1.1 | Env config with startup validation |
| `@nestjs/jwt` | 12.0.5 | Sign and verify JWTs without Passport (fewer dependencies) |
| `@nestjs/throttler` | 6.8.0 | Login rate limit (ADR-0011) |
| `@nestjs/terminus` | 12.2.0 | Health endpoints (ADR-0012) |
| `nestjs-pino`, `pino`, `pino-http` | 5.3.2 / 10.4.0 / 11.0.0 | Structured JSON logs carrying `correlation_id` |
| `prisma`, `@prisma/client`, `@prisma/adapter-pg`, `pg` | **7.10.1** ×3 / 8.23.1 | ORM; the v7 driver adapter is mandatory (D5) |
| `class-validator`, `class-transformer` | 0.15.1 / 0.5.1 | DTO validation at every boundary (the standard Nest pipe) |
| `@node-rs/argon2` | 2.2.2 | Password hashing. Ships a prebuilt `win32-x64-msvc` binary, so no node-gyp toolchain |
| `redis` (node-redis) | 6.4.0 | Read-only client for the `live:v1` read model |
| `ajv`, `ajv-formats` | 8.20.0 / 3.0.1 | Runtime validation against JSON Schema 2020-12 (`Ajv2020`) |
| `reflect-metadata`, `rxjs` | 0.2.2 / 7.8.2 | Nest peer dependencies |

**TypeScript (dev)**

| Package | Version | Why |
|---|---|---|
| `typescript` | **6.0.3** | D4 |
| `@nestjs/cli`, `@nestjs/testing` | 12.0.15 / 12.6.3 | Build and test harness |
| `jest`, `ts-jest`, `@types/jest` | 30.5.2 / 29.4.15 / 30.0.0 | Test runner (CLAUDE.md stack) |
| `supertest`, `@types/supertest` | 7.3.2 / 7.2.1 | HTTP e2e tests |
| `testcontainers`, `@testcontainers/postgresql`, `@testcontainers/redis` | 12.2.2 | Adapter integration tests (D1) |
| `eslint`, `typescript-eslint`, `eslint-plugin-boundaries`, `prettier` | 10.16.0 / 8.74.0 / 7.4.5 / 3.10.2 | Lint and module-boundary enforcement (ADR-0002) |
| `json-schema-to-typescript` | 16.0.0 | Generate TS types from the contracts (ADR-0005) |
| `lefthook` | 2.3.1 | Git hooks for both languages from one config file; ships a prebuilt binary (ADR-0015) |
| `@types/node`, `@types/pg` | 24.19.4 / 8.23.1 | Types. `@types/node` is held to the Node 24 line (`latest` is 26.x) |

**Python (uv workspace, Python 3.12)**

| Package | Version | Used by | Why |
|---|---|---|---|
| `confluent-kafka` | 2.16.2 | simulator, worker | Kafka client on librdkafka (ADR-0013), with asyncio `aio` classes |
| `pydantic`, `pydantic-settings` | 2.14.4 / 2.16.4 | all | Models and env config |
| `redis` | 8.2.0 | worker | asyncio Redis client |
| `numpy` | 2.5.5 | simulator | Seeded PCG64 generators per robot (ADR-0009) |
| `pyyaml` | 6.0.4 | simulator | Scenario files |
| `httpx` | 0.29.0 | simulator | Async REST client for registration |
| `structlog` | 26.1.0 | simulator, worker | Structured JSON logs |
| dev: `pytest`, `pytest-asyncio` | 9.2.0 / 1.5.0 | all | Tests |
| dev: `ruff`, `mypy`, `types-PyYAML` | 0.17.6 / 2.4.1 / latest | all | Lint and strict typing |
| dev: `testcontainers` | 4.15.0 | worker, simulator | Integration tests (D1) |
| dev: `jsonschema` | 4.26.0 | contracts | Fixture tests against the raw schemas |
| dev: `datamodel-code-generator` | 0.108.0 | contracts | Pydantic generation (ADR-0005) |

**CI-only tools** (run in GitHub Actions, not added to the project): `pip-audit` via `uvx` on the exported lock, and Trivy or an equivalent image scanner. Exact actions and versions are verified when the workflows are written:
- `actions/checkout`, `actions/setup-node`, `pnpm/action-setup`, `astral-sh/setup-uv`
- `dorny/paths-filter`
- `docker/build-push-action`, `actions/attest-build-provenance`
- `github/codeql-action`, `actions/dependency-review-action`
- `googleapis/release-please-action`
- a Conventional Commits PR-title check

**Images:** `apache/kafka:4.3.2`, `postgres:18` (exact patch pinned at implementation), `redis:8.6-alpine`. MongoDB is not used until Phase 2.

> **Update 2026-12-07:** P1-03 pinned `postgres:18.7-alpine`. Dependabot then moved Kafka to `4.4.0` (PR #3) and Redis to `8.12.0-alpine` (PR #4); both passed the compose smoke test. Dependabot ignores major upgrades of Postgres and Kafka.

**Spike only** (installed in the scratchpad, never in the repo): `@confluentinc/kafka-javascript` 1.11.1. The backend gets a Kafka client only in Phase 2, when it first consumes.

**Deliberately not added:** a Python UUID library (UUIDv7 is built deterministically, as described in Slice 3), Passport, KafkaJS (unmaintained since 2023), `@testcontainers/kafka` (the Kafka adapters are Python-only in Phase 1).

## 6. Files and directories created (only what Phase 1 needs)

```
package.json · pnpm-workspace.yaml · pnpm-lock.yaml · pyproject.toml · uv.lock · .python-version
.env.example · eslint.config.mjs · .prettierrc · tsconfig.base.json
apps/backend/                   NestJS: config, logging, health, auth, fleet, live-state; prisma/
services/telemetry-worker/      Python worker (no HTTP)
robotics/python-simulator/      Python simulator + scenarios/warehouse-1.yaml
packages/event-contracts/       + gen/ts, gen/python (committed), read-models/, package.json, pyproject.toml
infrastructure/compose/         compose.yaml (profile infra), kafka-init
.github/workflows/{ci,cd,codeql,release-please}.yml · .github/dependabot.yml · .github/pull_request_template.md
lefthook.yml · release-please-config.json · .release-please-manifest.json
apps/backend/Dockerfile · services/telemetry-worker/Dockerfile · robotics/python-simulator/Dockerfile · scripts/smoke (stack smoke test)
docs/architecture/adr/0014-toolchain-version-pins.md · docs/architecture/adr/0015-ci-cd-and-delivery-workflow.md (written)
```

Edited: `.gitignore` (D3), ADR-0013 (spike results), CLAUDE.md (Commands), README (Getting started), the docs status banners, and the backlog.

## 7. Trade-offs

| Choice | Benefit | Cost |
|---|---|---|
| Testcontainers now (D1) | Honest DoD; adapters proven against real Postgres, Redis and Kafka | Slower test runs; RAM peaks during integration tests (run them with the infra profile stopped) |
| No Kafka in the backend in Phase 1 | Smaller surface; no dual write (D2) | `robot.registered` is not yet emitted |
| Lua compare-and-set on the Redis hash | Atomic guard against redelivered or reordered samples | One more piece to test (covered by the integration test) |
| Committed generated code (D3) | Reviewable contract diffs; no generator needed at runtime | Larger PRs; needs the drift check |
| A single per-robot sequence counter | A correct guard over one ordered stream | Heartbeat and telemetry are coupled through the counter (fine, since one producer per robot) |

## 8. Risks

| Risk | Mitigation |
|---|---|
| ~~`AIOConsumer` lacks a usable pause/resume~~ | **Resolved by the spike:** it works |
| Produce-to-consume latency, p95 ≈ 320–400 ms on the laptop | Not a Phase 1 blocker. Tuning is a Phase 3 input, before the freshness target |
| ~~The Prisma 7 generator output vs Nest's CommonJS build~~ | **Resolved by the spike:** `moduleFormat = "cjs"` and `importFileExtension = "js"` (ADR-0014) |
| ~~Codegen chokes on `allOf`/`const`~~ | **Resolved by the spike:** both generators handle them; the Pydantic datetime gap is fixed by a type mapping |
| Docker RAM (8 GB VM) during integration tests | Memory caps; integration tests run with the infra profile stopped |
| Windows signal handling in asyncio | `signal.signal` fallback; the SIGTERM test runs on Linux |
| Flaky integration or smoke tests erode trust in CI | Fix or quarantine with an issue; never retry silently |
| Dependabot's uv support has known lockfile issues | `uv lock --check` in CI; review the Dependabot PRs |
| Slow PR loop (integration and smoke take minutes) | Path filters; Docker layer cache; the fast jobs report first |

## 9. Estimate

Roughly 10 to 13 working days for one developer: spike 1, scaffold + CI + repo 2, compose/contracts 1.5, simulator 2, backend 2–3, worker + API 1.5, Dockerfiles/smoke/CD + docs 1.5. This is a target, not a measurement.

## 10. Interview angles for this phase

Byte-for-byte determinism (seeded RNG, sim clock, deterministic UUIDv7) · atomic sequence guard vs SET NX dedupe · commit-after-process and what at-least-once means for the Redis read model · why the backend has no Kafka yet (dual write) · driver adapters in Prisma 7 · Kafka's two listeners (host vs container advertised addresses) · the Windows vs POSIX signal model · trunk-based development with a protected `main` and an aggregate required check · why CI is the gate and hooks are only fast feedback · SHA-pinned actions and least-privilege tokens (supply chain) · release automation from Conventional Commits.

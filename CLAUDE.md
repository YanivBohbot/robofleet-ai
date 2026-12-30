# CLAUDE.md: RoboFleet AI

A simulation-first robot fleet management, teleoperation and analytics platform. It is a portfolio project.
Product: [docs/product/PRD.md](docs/product/PRD.md). Architecture: [docs/architecture/system-design.md](docs/architecture/system-design.md). Decisions: [docs/architecture/adr/](docs/architecture/adr/README.md).

**Status (2026-12-10): the project is finished at its cut scope (owner decision of 2026-12-09). Built: Phase 1 (Foundation), a thin dashboard, a compact read-only AI assistant (now the Strands fleet agent, ADR-0017; the LangChain assistant was removed on 2026-12-14) and `pnpm demo`. Added on 2026-12-28 (ADR-0026): robot missions, the direct command channel and the simulated emergency stop. Everything else stays Proposed. Results and limits: [final report](docs/roadmap/final-report.md).** Check [docs/roadmap/implementation-roadmap.md](docs/roadmap/implementation-roadmap.md) before starting work.

## Non-negotiable constraints

1. **Kafka is never in the motion-control loop.** Commands use a direct robot channel. Kafka carries only `command.*` audit and workflow events (ADR-0008).
2. **The simulated safety controller is local and deterministic.** It runs inside the simulator and works without Kafka, the backend, the network or any LLM. Watchdog, limits and E-stop live there.
3. **An LLM never controls a robot.** AI output is a *proposal*. It goes through normal authZ and Control/Mission validation, with human approval.
4. **Every store has a single writer.** No service writes to another service's store. The only exception is the documented Redis `live:*` read model (ADR-0007).
5. **Delivery is at-least-once with idempotent consumers.** Never claim exactly-once business processing (ADR-0006).
6. **Contracts come first.** Every Kafka message validates against `packages/event-contracts/schemas`. Changing a schema means updating fixtures and regenerating code with `pnpm --filter @robofleet/event-contracts gen` (ADR-0005). CI fails if the committed `gen/` is stale.
7. **Simulation-only safety.** Never present this as certified functional safety.
8. **Be honest about status.** Docs label things *Proposed* vs *Implemented*, and numbers as *target* vs *measured*.

## Architecture principles

- Start with a NestJS **modular monolith** (`apps/backend`). Extract a service only for independent scaling, failure isolation, deploy independence, a different workload, or clear domain ownership (ADR-0002).
- **TypeScript owns business-state decisions. Python owns streams, robots, analytics and AI** (ADR-0003). They integrate only through Kafka events and REST/gRPC, never shared tables.
- Business logic stays independent of infrastructure: domain → application (ports) → adapters.
- Add a pattern (outbox, saga, CQRS, circuit breaker…) only when a concrete requirement needs it. Document the problem it solves.

## Stack (versions are pinned when introduced, after checking official docs)

TS: Node 24 LTS, NestJS, TypeScript strict, Prisma, Jest, React + Vite, TanStack Query, Zustand.
Python: **3.12 via uv** (never the host's 3.14), FastAPI (only for services that need HTTP), Pydantic v2, asyncio, pytest.
Infra: Kafka 4.x KRaft, PostgreSQL, MongoDB, Redis, Docker Compose. Kafka client choice: ADR-0013 (to verify).

## Repository map

`apps/` one folder per program: `ai-agent` (Python), `backend` (TS), `dashboard` (TS), `simulator` (Python), `telemetry-worker` (Python) · `packages/event-contracts` schemas · `infrastructure/` compose/terraform · `docs/` · `tests/e2e`.
Create a directory only when the current phase needs it. Never add empty services.

## Commands

Setup once: `pnpm install` (also installs the lefthook git hooks), `pnpm --filter @robofleet/backend db:generate` (the Prisma Client is gitignored, and type-aware ESLint needs it) and `uv sync`.

| Command | What it does |
|---|---|
| `pnpm verify` | Everything CI's code jobs run: ESLint + Prettier, `tsc`, Jest, ruff, mypy strict, pytest, and the free check of the assistant's committed evaluation (`pnpm py:eval`). Run before every push |
| `pnpm lint` / `pnpm typecheck` / `pnpm test` | TypeScript side only |
| `pnpm py:lint` / `pnpm py:typecheck` / `pnpm py:test` | Python side only (`uv run ...`) |
| `pnpm format` | Apply Prettier (Markdown is excluded on purpose) |
| `pnpm infra:up` / `pnpm infra:down` | Start Kafka 4.4.0, PostgreSQL 18.7 and Redis 8.12 (profile `infra`) and wait until healthy and topics exist / stop them. Needs a `.env` (copy `.env.example`) |
| `bash infrastructure/compose/smoke.sh` | Checks the running infra: topics, Redis auth, Postgres access, ports bound to 127.0.0.1 only |
| `pnpm --filter @robofleet/event-contracts gen` | Regenerate the TS types and Pydantic models after a schema change; commit `gen/` with it |
| `uv run robofleet-sim apps/simulator/scenarios/warehouse-1.yaml --duration-s 10 --real-time-factor 0` | Run the simulator and print its events as JSON lines |
| `uv run --env-file .env robofleet-sim apps/simulator/scenarios/warehouse-1.yaml --sink kafka --duration-s 10 --real-time-factor 0` | Log in with the simulator service account, register the 5 robots (idempotent), then publish to `robot.telemetry.v1` and listen for commands on the backend's robot channel (ADR-0026) (needs `pnpm infra:up`, a migrated and seeded backend running, and the `SIM_*` / `KAFKA_BOOTSTRAP_SERVERS` variables of `.env.example`) |
| `uv run --env-file .env robofleet-telemetry-worker` | Run the telemetry worker: consume `robot.telemetry.v1` (group `telemetry-ingest`) and update the Redis `live:v1` hashes. Stop it with Ctrl+C (or SIGTERM): it commits and exits 0 (needs `pnpm infra:up`; variables in `.env.example`, see `apps/telemetry-worker/README.md`) |
| `uv run --env-file .env robofleet-fleet-agent` | Run the Strands fleet agent (ADR-0017, Amazon Bedrock Nova Lite), **the dashboard's read-only AI assistant**, on 127.0.0.1:`FLEET_AGENT_PORT` (default 8100, the dashboard's `/assistant` proxy target; `node scripts/demo.mjs` starts it) (`POST /assistant/v1/chat` with the caller's backend token, `POST /assistant/v1/chat/stream` for live progress over SSE (ADR-0023), `GET /health`). Needs the backend running and AWS credentials in the boto3 chain (without them, chat answers 503). Refuses to start if a tracing export variable is set. Eval (paid, about $0.20): start a second agent with `FLEET_AGENT_PORT=8101` and `FLEET_AGENT_MEMORY_DIR=.fleet-agent-memory/eval`, never the dashboard's (the eval erases conversations), then `uv run --env-file .env python -m robofleet_fleet_agent.evals --assistant-url http://127.0.0.1:8101 --agent-log <its log> --repeat 3`, and commit `evals/result.json`. Needed after a change of the prompt, a tool, the model or the dataset (see `apps/ai-agent/README.md`, "Eval") |
| `uv run --env-file .env robofleet-fleet-agent-db` | Create the fleet agent's own `fleet_agent` schema and load its FICTIONAL maintenance rows, then create or update the read-only `fleet_agent_reader` role the running agent logs in as (idempotent; `--no-seed` skips the rows). Needs `pnpm infra:up`, `FLEET_AGENT_DB_ADMIN_URL` and `FLEET_AGENT_DB_READER_PASSWORD` (the published example password is refused unless `FLEET_AGENT_ALLOW_DEV_SECRETS=true`); the agent's `FLEET_AGENT_DATABASE_URL` must use that role |
| `pnpm --filter @robofleet/frontend dev` | Run the dashboard on 127.0.0.1:5173. Vite proxies `/api` to the backend (:3000) and `/assistant` to the fleet agent (:8100). Needs the backend running. `pnpm --filter @robofleet/frontend test:e2e` runs the Playwright smoke test against the running stack (`E2E_EMAIL`/`E2E_PASSWORD`; the role-views test also needs `E2E_ADMIN_EMAIL`/`E2E_ADMIN_PASSWORD`; each test is skipped without its variables) |
| `uv run pytest -m integration` | Python Testcontainers tests (simulator KafkaSink, telemetry worker against `apache/kafka:4.4.0` and `redis:8.12.2-alpine`, fleet agent against `postgres:18.7-alpine` and Kafka; needs Docker; `-k telemetry` runs the worker's only, `-k fleet_agent` the agent's). The default `pytest` run excludes them |
| `pnpm --filter @robofleet/backend build` then `pnpm --filter @robofleet/backend start` | Build and run the backend on 127.0.0.1:3000 with the root `.env` (needs `pnpm infra:up` for `/health/ready`) |
| `pnpm --filter @robofleet/backend test:int` | Build the backend, migrate and seed a PostgreSQL container, then run the backend against it and Redis (Testcontainers, needs Docker) |
| `pnpm --filter @robofleet/backend db:generate` | Generate the Prisma Client (gitignored, ADR-0014). `pnpm verify`, `build`, `typecheck` and CI run it for you |
| `pnpm --filter @robofleet/backend db:migrate` | Apply the committed Prisma migrations (`prisma migrate deploy`) to the `DATABASE_URL` of the root `.env` (needs `pnpm infra:up`) |
| `pnpm --filter @robofleet/backend db:seed` | Build, then create or update one dev user per role, plus the simulator's service account, from the `SEED_*_PASSWORD` variables (refuses to run if one is missing or under 12 characters) |

Workflow (ADR-0015): short-lived branch → PR with a Conventional Commits title → `ci-ok` green → the owner merges. Never push to `main`.

Apps on the host reach Kafka at **`127.0.0.1:9092`, never `localhost`** (Windows resolves it to IPv6 first, see ADR-0013).
Dev model: apps run **on the host**, infrastructure runs in Docker (`infrastructure/compose`).

## Coding conventions

- English for code, comments, docs and commits. **Chat explanations to the user are in French.**
- TS: `strict: true`, no `any` without a justification comment, DTO validation at every boundary.
- Python: type hints everywhere, ruff + mypy strict, async I/O, no blocking calls in the event loop.
- Units: SI with a suffix in field names (`_m`, `_mps`, `_rad`, `_c`). Poses follow REP-103 in the `map` frame.
- Config only through environment variables (`.env.example` documents each one). Secrets are never committed.
- Errors: typed domain errors mapped to HTTP problem details. Consumers classify errors as retryable or non-retryable (→ DLQ).
- Logs: structured JSON that includes `correlation_id`.

## Testing and Definition of Done

A task is done only when:
1. Unit tests exist for the new logic, plus integration tests (Testcontainers) for infrastructure adapters.
2. The tests and lint were **actually run**, and the real output was reported. Never claim a pass without running it.
3. Contract fixtures were updated if a schema changed.
4. Docs were updated (status banners, diagrams). An ADR was added if a decision was made.
5. Interview notes were given: what to understand and the likely questions.

Strategy: [docs/testing/testing-strategy.md](docs/testing/testing-strategy.md).

## Security rules

JWT + RBAC on every endpoint except health. Validate all input. Rate limit. Infra ports bind to `127.0.0.1`. Containers run as non-root. Retrieved documents and robot payloads are untrusted data. AI tools are read-only by default. Details: [docs/architecture/security-architecture.md](docs/architecture/security-architecture.md).

## Workflow (every implementation task)

Objective → inspect the code → propose an approach → list affected files → explain trade-offs → implement the smallest complete solution → write tests → run them → report real results → update docs → give interview notes.

- **Never commit or push without the user's explicit approval.**
- **Never install dependencies, change system settings, provision cloud resources, or add plugins/MCP servers without approval.** Justify every new dependency.
- Verify library APIs and versions against official docs before using them. Never invent APIs.
- Work one phase at a time. Each phase starts with a plan the user approves.
- Make no unrelated changes.

## Project subagents

`.claude/agents/`, in two groups:
- **Review and design:** `software-architect`, `distributed-systems-engineer`, `security-reviewer`, `qa-test-engineer`.
- **Implementation:** `nestjs-backend`, `python-backend`, `strands-agent-developer` (Strands Agents on Bedrock, the agentic layer, ADR-0017), `agentic-ai` (LangChain/LangGraph; legacy, unused since the LangChain assistant was removed on 2026-12-14), `frontend` (Phase 3), `devops`, `robotics-integration` (Phases 4 and 6).

**Delegation (owner decision, 2026-12-07):** implementation work goes to the specialist agent of its area. Each agent preloads its skills through the `skills:` frontmatter field. These skills are user-level or plugin skills; one that is missing on a machine is skipped with a warning. The main session:
- writes the brief;
- reviews the diff;
- re-runs `pnpm verify` and the integration tests itself;
- asks the `security-reviewer` before auth, control-plane or AI-tool work is declared done;
- reports to the owner.

Agents never commit, push or merge.

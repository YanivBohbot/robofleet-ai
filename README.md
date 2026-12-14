# RoboFleet AI

**Intelligent Robotic Fleet Management, Teleoperation and Analytics Platform.** It is simulation-first: no robot hardware is required.

> **Project status (2026-12-09):**
> - **Built:** the full architecture (Phase 0) and a working, tested slice: a simulator, Kafka, a telemetry worker, Redis live state, a NestJS API with login and roles, a React dashboard, and a read-only AI fleet assistant.
> - **Designed, not built:** everything else, kept as **Proposed** after an owner scope decision on 2026-12-09 ([roadmap](docs/roadmap/implementation-roadmap.md)): missions and control, history, ROS 2 and production engineering.
>
> Every architecture document is marked **Proposed** or **Implemented**. Performance numbers are **targets** until measured.

RoboFleet AI is a centralized operations platform for fleets of autonomous mobile and humanoid robots in industrial warehouses. It covers fleet registry, real-time telemetry, missions, safe teleoperation, incidents, analytics, and an AI operations assistant. The architecture is polyglot (NestJS + Python) and event-driven (Kafka).

> Independent portfolio project, inspired by the engineering challenges of companies such as Mentee Robotics (Mobileye). It is **not affiliated** with Mobileye or Mentee Robotics.
> **Safety disclaimer:** every safety mechanism here is a *simulated* safety controller for learning purposes. It is **not** a certified functional-safety system (ISO 13849 / IEC 61508) and must never be used to control physical machines.

## Demo

![Dashboard: hero card with fleet numbers, pastel tiles, 3D floor view, alerts and the session battery chart](docs/assets/dashboard.png)

The 3D view is the default when the browser has WebGL; a 2D map is one click away. The 3D code is a separate chunk, so the 2D map does not download it. A click on a robot in the scene selects it:

![Dashboard in the 3D view: a robot selected by clicking it in the scene](docs/assets/dashboard-3d.png)

The five simulated robots move on the map, and the dashboard polls the live state every second. The assistant answers fleet questions from read-only data. It refuses any request to control a robot:

![Assistant: an answer from live data, and a refused control request](docs/assets/assistant.png)

Each role gets its own view, built on the existing read APIs: an operations view for fleet operators, a health watchlist for maintenance engineers, per-robot telemetry for robotics engineers, and the robot registry for admins. Observers see the overview only. The views display data; commands (missions, teleoperation, E-stop) are Phase 4 and not built. Details: [Views by role](apps/frontend/README.md#views-by-role).

![Diagnostics view: one robot's telemetry in the map frame, its registry record, and the raw live JSON](docs/assets/view-diagnostics.png)

Measured results, what stays Proposed, and the known limitations: [final report](docs/roadmap/final-report.md).

## Architecture at a glance

What runs today (solid lines) and what is designed but not built (dashed):

```mermaid
flowchart LR
  SIM[Python robot simulator] -- telemetry/heartbeat --> K[(Kafka)]
  SIM -- registers robots --> BE
  K --> TW[Python telemetry worker] --> R[(Redis live state)]
  BE[NestJS modular backend] --> PG[(PostgreSQL)]
  BE -- reads --> R
  UI[React dashboard] -- REST, polled every 1 s --> BE
  UI -- questions --> AI[AI fleet agent<br/>read-only, Strands + Bedrock]
  AI -- GET only, caller's token --> BE
  TW -. Proposed .-> M[(MongoDB history)]
  BE <-. "Proposed: WebSocket, missions, control" .-> UI
```

**Diagrams:** [eight illustrated diagrams](docs/diagrams/README.md) explain the system end to end: overview, telemetry flow, login and roles, use cases, local deployment, and how the Strands fleet agent answers a question, is built and is protected.

![System overview](docs/diagrams/01-system-overview.svg)

Read [docs/architecture/system-design.md](docs/architecture/system-design.md) first, then the [ADRs](docs/architecture/adr/README.md). The skills each deliverable demonstrates are mapped in the [PRD](docs/product/PRD.md#8-portfolio-deliverables-mapped-to-target-role-skills).

## Repository map

| Path | Content | Status |
|---|---|---|
| [docs/](docs/README.md) | Product, architecture, ADRs, contracts, roadmap, testing | Phase 0, done |
| [packages/event-contracts/](packages/event-contracts/README.md) | JSON Schemas, golden fixtures, generated TS types and Pydantic models | **Implemented** (Phase 1) |
| [apps/backend/](apps/backend/README.md) | NestJS modular monolith: config, logging, health, login and roles (JWT), robot registry, live robot state | **Implemented** (Phase 1) |
| [robotics/python-simulator/](robotics/python-simulator/README.md) | Multi-robot simulator (sim clock, seeded scenarios, deterministic events), registers its robots and publishes to Kafka | **Implemented** (Phase 1) |
| [services/telemetry-worker/](services/telemetry-worker/README.md) | Python Kafka consumer that keeps the Redis live state (sequence guard, at-least-once) | **Implemented** (Phase 1) |
| [apps/frontend/](apps/frontend/README.md) | React + Vite dashboard: login, fleet table, warehouse map, robot detail, assistant chat, views by role | **Implemented**, thin (polling, no WebSocket) |
| [services/fleet-agent/](services/fleet-agent/README.md) | The dashboard's read-only AI assistant: Strands Agents on Amazon Bedrock (Nova Lite), FastAPI; 6 read-only tools (backend GETs with the caller's token, its own PostgreSQL schema, the telemetry topic), refuses robot control (ADR-0017) | **Implemented** (step A1; eval not yet run) |
| [infrastructure/compose/](infrastructure/compose/compose.yaml) | Docker Compose: Kafka KRaft, PostgreSQL, Redis | **Implemented** (Phase 1) |
| [scripts/demo.mjs](scripts/demo.mjs) | `pnpm demo`: starts the whole demo with one command | **Implemented** |

## Roadmap

Phase 0 Architecture (done) → 1 Foundation (done) → 2 Event hardening → 3 Dashboard (**MVP**, thin version built) → 4 Missions & control → 5 Service extraction → 6 ROS 2 / Gazebo → 7 Agentic AI (compact Strands fleet agent built) → 8 Production engineering.
On 2026-12-09 the scope was cut to fit the time left: the phases and parts not built stay **Proposed**, with their design in the docs. Details are in [docs/roadmap/implementation-roadmap.md](docs/roadmap/implementation-roadmap.md).

## Prerequisites (verified on the dev machine on 2026-12-06)

Node.js 24 LTS · pnpm · Python 3.12 (pinned through uv; the host default 3.14 is not used) · uv · Docker Desktop (WSL2 backend) · Git.
Later phases: WSL2 Ubuntu 24.04 (ROS 2 / Gazebo), Terraform (Phase 8).

## Getting started

Requires Node 24, pnpm 12, uv and Docker Desktop (see Prerequisites).

```bash
pnpm install   # TypeScript deps + git hooks (lefthook)
uv sync        # Python 3.12 environment and dev tools
pnpm verify    # lint, type-check and tests for both languages (same checks as CI)

cp .env.example .env   # then fill in JWT_SECRET, the SEED_*_PASSWORD values and the FLEET_AGENT_DB_* values
pnpm demo              # infra, migrations, seed, then backend, worker, assistant, dashboard and simulator
```

Then open http://127.0.0.1:5173 and log in as `observer@robofleet.local` with the `SEED_OBSERVER_PASSWORD` of your `.env`. The five simulated robots move on the map, and the assistant answers questions such as "Which robot has the lowest battery?". It refuses requests to move or stop a robot.

`pnpm demo`:
- Writes each app's logs to `.demo-logs/`.
- Stops the apps on Ctrl+C. Run it from PowerShell or Windows Terminal: Git Bash does not forward Ctrl+C to native processes.
- Leaves the infrastructure running. `pnpm infra:down` stops it.
- First deletes the Redis `live:v1` keys. This works around known limitation P2-09: a restarted simulator starts its sequence at 0, and the worker would otherwise ignore it until it passed the old sequence. `--keep-live-state` skips this step.
- `--help` lists all the options.

The assistant is the Strands fleet agent ([services/fleet-agent](services/fleet-agent/README.md)). It calls Amazon Bedrock with the AWS credentials of the standard boto3 chain (`aws configure` or `AWS_PROFILE`; never in `.env`). Without them it still starts: it refuses control requests, but every other question answers 503. `pnpm demo` also creates its own database schema and read-only role (`robofleet-fleet-agent-db`); if `FLEET_AGENT_DB_ADMIN_URL` / `FLEET_AGENT_DB_READER_PASSWORD` are missing or refused, it warns and starts the agent without its maintenance-history tool. The earlier LangChain/OpenAI assistant was removed on 2026-12-14 (ADR-0016, superseded by ADR-0017).

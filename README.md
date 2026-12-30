# RoboFleet AI

**A control room for a fleet of warehouse robots: live telemetry, a 3D floor view, role-based dashboards, and a read-only AI assistant built with Strands Agents on Amazon Bedrock.**

Everything runs on one laptop with a robot simulator, so no hardware is needed.

![RoboFleet AI dashboard: fleet summary, 3D floor view, alerts and battery chart](docs/assets/dashboard.png)

> Independent portfolio project. Safety features are **simulated only**: this is not a certified functional-safety system and must never control real machines.

## What it does

- **Watch the fleet live.** Five simulated robots stream telemetry: pose, battery, temperature and status. The dashboard updates every second.
- **See the floor in 3D or 2D.** Click a robot in the scene to inspect it.
- **Send a robot, or stop it.** Click a point on the map, follow the robot, cancel. One click triggers a simulated emergency stop.
- **Get a view per role.** Fleet operators, maintenance engineers, robotics engineers, admins and observers each get the screen they need.
- **Ask the AI assistant.** "Which robot has the lowest battery?", "Show robot 2's maintenance history", "What is robot 3's battery trend?" It answers from live data and **refuses any request to move or stop a robot**.

![Operations view: robot 1 on its way to point C, with the emergency stop button](docs/assets/view-operations.png)

| 3D floor view | AI assistant |
|---|---|
| ![3D view with a selected robot](docs/assets/dashboard-3d.png) | ![Assistant answering from live data and refusing a control request](docs/assets/assistant.png) |

## How it works

![System overview](docs/diagrams/01-system-overview.svg)

1. **Simulator** (Python) moves five robots and publishes telemetry to **Kafka**.
2. **Telemetry worker** (Python) consumes Kafka and keeps each robot's latest state in **Redis**. Old or duplicate events are ignored.
3. **Backend** (NestJS) handles login, roles and the robot registry (**PostgreSQL**), and serves the live state.
4. **Dashboard** (React, three.js) polls the backend and draws the fleet.
5. **Fleet agent** (Strands Agents + Bedrock Nova Lite) answers questions. Its tools are read-only: the backend API, called with the user's own token, a maintenance table and the Kafka stream.

Four rules shape the design:
- an LLM never controls a robot;
- Kafka is never in a robot's control loop;
- every database has a single writer;
- safety is simulated, never certified.

### The AI agent

Each question passes through a series of checks before and during the model run:
- rate limits;
- a control-request refusal before the model is called;
- an allow-list and a call budget for the tools;
- a robot-visibility check before data is read;
- a read-only database role.

![Fleet agent request flow](docs/diagrams/06-agent-request-flow.svg)

More diagrams, each checked against the code: [telemetry flow](docs/diagrams/02-telemetry-flow.md), [login and roles](docs/diagrams/03-auth-and-roles.md), [use cases](docs/diagrams/04-use-cases.md), [local deployment](docs/diagrams/05-deployment-local.md), [agent components](docs/diagrams/07-agent-components.md), [agent security](docs/diagrams/08-agent-security.md). Start from the [diagram index](docs/diagrams/README.md).

## Tech stack

| Area | Tools |
|---|---|
| Backend | Node 24, NestJS, TypeScript strict, Prisma, PostgreSQL 18, JWT + role-based access |
| Streaming | Kafka 4.4 (KRaft), Redis 8.12, versioned JSON Schema contracts with generated TS and Python types |
| Python | Python 3.12 (uv), asyncio, Pydantic v2, FastAPI |
| AI | Strands Agents, Amazon Bedrock (Nova Lite), structured output, hooks, evals |
| Frontend | React 19, Vite, TanStack Query, three.js (react-three-fiber) |
| Quality | 1,250+ automated tests (Jest, Vitest, pytest, Testcontainers, Playwright), ESLint, ruff, mypy strict, CodeQL, dependency audits in CI |

## Run it locally

You need Node 24, pnpm, [uv](https://docs.astral.sh/uv/) and Docker Desktop. The AI assistant also needs AWS credentials with Bedrock access (`aws configure`); without them, the rest still runs.

```bash
pnpm install && uv sync   # dependencies and git hooks
cp .env.example .env      # then set the FLEET_AGENT_DB_* values
node scripts/dev-secrets.mjs   # random JWT_SECRET, login and simulator passwords instead of the published ones
pnpm demo                 # starts the infrastructure, backend, worker, assistant, dashboard and simulator
```

Open http://127.0.0.1:5173 and log in as `observer@robofleet.local` with the `SEED_OBSERVER_PASSWORD` from your `.env`. The other roles use `admin@`, `fleet-operator@`, `maintenance-engineer@` and `robotics-engineer@robofleet.local`.

- `pnpm verify` runs the same lint, type checks and tests as CI.
- `pnpm infra:down` stops Docker.
- Every command is listed in [CLAUDE.md](CLAUDE.md#commands).

## Project layout

```
apps/backend                NestJS API: auth, roles, robot registry, live state
apps/frontend               React dashboard (2D/3D, views by role, assistant chat)
services/fleet-agent        Strands AI agent on Amazon Bedrock
services/telemetry-worker   Kafka → Redis live state
robotics/python-simulator   deterministic multi-robot simulator
packages/event-contracts    JSON Schemas, fixtures, generated types
infrastructure/compose      Kafka, PostgreSQL, Redis (Docker)
docs/                       architecture, ADRs, diagrams, roadmap
```

## Status and docs

**Built and tested:**
- the simulator, Kafka pipeline, live state, API with roles, missions, manual driving and simulated emergency stop, dashboard and AI agent;
- every design decision recorded as an [ADR](docs/architecture/adr/README.md).

**Designed but not built:** labelled *Proposed* in the docs. This covers incidents and alerts, ROS 2/Gazebo and cloud deployment.

Read more:
- [system design](docs/architecture/system-design.md)
- [roadmap](docs/roadmap/implementation-roadmap.md)
- [final report with measured results](docs/roadmap/final-report.md)
- [product requirements](docs/product/PRD.md)

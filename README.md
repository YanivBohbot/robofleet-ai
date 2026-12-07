# RoboFleet AI

**Intelligent Robotic Fleet Management, Teleoperation and Analytics Platform.** It is simulation-first: no robot hardware is required.

> **Project status: Phase 0 (Product & Architecture) done; all ADRs accepted on 2026-12-06. Phase 1 (Foundation) in progress: monorepo tooling, CI and contract tests in place; no application code yet.**
> Every architecture document is marked **Proposed** or **Implemented**. Performance numbers are **targets** until measured.

RoboFleet AI is a centralized operations platform for fleets of autonomous mobile and humanoid robots in industrial warehouses. It covers fleet registry, real-time telemetry, missions, safe teleoperation, incidents, analytics, and an AI operations assistant. The architecture is polyglot (NestJS + Python) and event-driven (Kafka).

> Independent portfolio project, inspired by the engineering challenges of companies such as Mentee Robotics (Mobileye). It is **not affiliated** with Mobileye or Mentee Robotics.
> **Safety disclaimer:** every safety mechanism here is a *simulated* safety controller for learning purposes. It is **not** a certified functional-safety system (ISO 13849 / IEC 61508) and must never be used to control physical machines.

## Architecture at a glance

```mermaid
flowchart LR
  SIM[Python robot simulator] -- telemetry/heartbeat --> K[(Kafka)]
  K --> TW[Python telemetry worker] --> M[(MongoDB history)] & R[(Redis live state)]
  TW -- lifecycle events --> K
  K --> BE[NestJS modular backend] --> PG[(PostgreSQL)]
  BE <-- REST / WebSocket --> UI[React operations dashboard]
```

Read [docs/architecture/system-design.md](docs/architecture/system-design.md) first, then the [ADRs](docs/architecture/adr/README.md). The skills each deliverable demonstrates are mapped in the [PRD](docs/product/PRD.md#8-portfolio-deliverables-mapped-to-target-role-skills).

## Repository map

| Path | Content | Status |
|---|---|---|
| [docs/](docs/README.md) | Product, architecture, ADRs, contracts, roadmap, testing | Phase 0, done |
| [packages/event-contracts/](packages/event-contracts/README.md) | JSON Schemas, golden fixtures, generated TS types and Pydantic models | **Implemented** (Phase 1) |
| [apps/backend/](apps/backend/README.md) | NestJS modular monolith | Skeleton **implemented** (P1-05): config, logging, errors, health; auth and fleet next |
| [robotics/python-simulator/](robotics/python-simulator/README.md) | Multi-robot simulator (sim clock, seeded scenarios, deterministic events) | Core **implemented** (P1-08); Kafka output in P1-09 |
| `services/telemetry-worker/` | Python Kafka consumer | Phase 1 |
| [infrastructure/compose/](infrastructure/compose/compose.yaml) | Docker Compose: Kafka KRaft, PostgreSQL, Redis (MongoDB in Phase 2) | **Implemented** (Phase 1) |
| `apps/frontend/` | React + Vite dashboard | Phase 3 |

## Roadmap

Phase 0 Architecture (done) → 1 Foundation → 2 Event hardening → 3 Dashboard (**MVP**) → 4 Missions & control → 5 Service extraction → 6 ROS 2 / Gazebo → 7 Agentic AI → 8 Production engineering.
Details are in [docs/roadmap/implementation-roadmap.md](docs/roadmap/implementation-roadmap.md).

## Prerequisites (verified on the dev machine on 2026-12-06)

Node.js 24 LTS · pnpm · Python 3.12 (pinned through uv; the host default 3.14 is not used) · uv · Docker Desktop (WSL2 backend) · Git.
Later phases: WSL2 Ubuntu 24.04 (ROS 2 / Gazebo), Terraform (Phase 8).

## Getting started

Requires Node 24, pnpm 12, uv and Docker Desktop (see Prerequisites).

```bash
pnpm install   # TypeScript deps + git hooks (lefthook)
uv sync        # Python 3.12 environment and dev tools
pnpm verify    # lint, type-check and tests for both languages (same checks as CI)

cp .env.example .env               # local dev values only
pnpm infra:up                      # Kafka, PostgreSQL, Redis on 127.0.0.1 (~15 s, ~0.5 GB RAM measured)
bash infrastructure/compose/smoke.sh
pnpm infra:down
```

So far: event contracts, infrastructure, the simulator core and the backend skeleton. Auth, fleet, Kafka output and the worker arrive during the rest of Phase 1 ([plan](docs/roadmap/phase-1-plan.md)).

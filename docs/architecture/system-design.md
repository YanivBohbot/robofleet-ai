# System Design

> **Status:** Proposed (Phase 0), partly implemented in Phase 1: the backend modules auth, fleet, live-state and health ([apps/backend](../../apps/backend/README.md)), the simulator and the telemetry worker. A thin Phase 3 dashboard is implemented ([apps/dashboard](../../apps/dashboard/README.md)): login, fleet table, SVG map and robot detail, which poll the REST API every second, plus an assistant chat panel tested against a mocked API only (not yet run against the real assistant service). Since 2026-12-28 the backend also has the control and mission modules: the robot command channel, the simulated emergency stop and missions to one point ([ADR-0026](adr/0026-robot-command-channel.md)), with their controls in the dashboard, and manual driving ([ADR-0027](adr/0027-manual-driving.md)). The realtime module and the dashboard's WebSocket gateway are still proposed. Sections are tagged by the phase that implements them. Last updated 2026-12-29.

## 1. System context

```mermaid
flowchart TB
  OP([Fleet operator])
  ENG([Robotics / maintenance engineer])
  ADM([Administrator])
  OP & ENG & ADM -- browser --> RF[RoboFleet AI platform]
  RF <-- "telemetry, heartbeats, acks / commands" --> ROB[Robots<br/>Stage A: Python simulator<br/>Stage B/C: ROS 2 + Gazebo]
  RF -. "Phase 7: LLM API (optional, approved)" .-> LLM[(LLM provider)]
  RF -. "Phase 7: vector DB (local default)" .-> VDB[(Vector store)]
```

## 2. Container architecture: MVP (Phases 1–3)

```mermaid
flowchart LR
  subgraph Edge["Simulated edge (Python)"]
    SIM["python-simulator<br/>robots · sim clock · scenarios · safety controller (P4)"]
  end
  subgraph Infra["Infrastructure (Docker Compose)"]
    K[(Kafka 4.x KRaft)]
    PG[(PostgreSQL)]
    R[(Redis)]
    M[(MongoDB)]
  end
  TW["telemetry-worker (Python)<br/>no HTTP server"]
  subgraph BE["apps/backend: NestJS modular monolith"]
    AUTH[auth]
    FL[fleet]
    LS[live-state]
    RT[realtime gateway]
    HC[health]
  end
  UI["apps/dashboard: React + Vite"]

  SIM -- "POST /robots (register)" --> FL
  SIM -- "robot.telemetry.v1" --> K
  K -- "group telemetry-ingest" --> TW
  TW -- "history (batched)" --> M
  TW -- "live:* read model" --> R
  TW -- "robot.lifecycle.v1" --> K
  K -- "group fleet-lifecycle" --> FL
  K -- "group realtime-{instance} (broadcast)" --> RT
  FL --> PG
  AUTH --> PG
  LS -. read-only .-> R
  UI -- REST --> AUTH & FL & LS
  UI <-- WebSocket --> RT
```

**Why the simulator publishes straight to Kafka in the MVP:** it saves building a gateway before there is anything to bridge. The `TelemetrySink` port keeps this swappable. In Phase 6 the **Robotics Gateway** becomes the only robot-facing producer and terminates robot authentication. Until then the simulator is a trusted component on a localhost-only network (known limitation A3).

## 3. Target container architecture (Phases 4–8)

```mermaid
flowchart LR
  UI[React dashboard] --> GW[API gateway P5]
  GW --> ID[Identity / OIDC P5]
  GW --> FLS[Fleet svc]
  GW --> MIS[Mission svc]
  GW --> CTL[Control svc P5]
  UI <-- WS --> RTG[Real-time gateway P5]
  CTL <-- "direct robot channel (WS/gRPC)" --> RGW[Robotics Gateway P6<br/>Python + rclpy]
  RGW <-- ROS 2 DDS --> GZ[Gazebo robots P6]
  RGW <-- "same channel" --> SIM[Python simulator]
  RGW --> K[(Kafka)]
  K --> TEL[Telemetry svc] & ANA[Analytics svc] & INC[Incident engine] & NOT[Notification svc] & RTG
  AI[Agentic AI svc P7<br/>LangGraph] -- "read-only APIs / MCP" --> FLS & MIS & TEL
  AI -- "proposals only" --> MIS
```

A service is extracted from the monolith only when one of the [§21 criteria](../roadmap/implementation-roadmap.md#extraction-criteria) applies. The expected order is Control (latency and failure isolation), then Real-time gateway (connection scaling), then Notification, Mission and Identity. See [ADR-0002](adr/0002-nestjs-modular-monolith-first.md).

## 4. Component view: `apps/backend` (MVP modules)

```mermaid
flowchart TB
  subgraph backend["apps/backend"]
    direction TB
    API["HTTP controllers + WS gateway<br/>(adapters in)"]
    subgraph modules
      AUTHM["auth: login, JWT, RolesGuard"]
      FLM["fleet: Robot aggregate, registration, lifecycle history"]
      LSM["live-state: LiveStateReader port"]
      RTM["realtime: conflation buffer, rooms"]
      HCM[health]
    end
    INFRA["infrastructure adapters: Prisma repos, Kafka consumer, Redis reader"]
  end
  API --> AUTHM & FLM & LSM & RTM
  FLM --> INFRA
  LSM --> INFRA
  LSM -. "RegisteredRobots port, wired by the composition root (P1-11)" .-> FLM
  RTM --> INFRA
```

The rules are:
- No module imports another module's repositories or Prisma models. Cross-module calls go through exported application services.
- Each module owns a Postgres schema (`fleet`, `identity`).

## 5. Responsibility split: NestJS vs Python

| Concern | NestJS / TypeScript | Python |
|---|---|---|
| Business state and invariants | Robots registry, missions, leases, incidents, users/RBAC | — |
| APIs | REST (OpenAPI), WebSocket, command authorization | FastAPI only where HTTP is needed (Analytics, AI) |
| Streams | Low-volume business consumers (lifecycle, missions) | High-volume telemetry validation, persistence, liveness, aggregation |
| Robotics | — | Simulator, ROS 2 bridge (rclpy), kinematics, safety controller |
| Data | Postgres via Prisma | MongoDB, Redis read model, Pandas/NumPy analytics |
| AI | — | LangGraph agents, RAG, evaluations |

See [ADR-0003](adr/0003-polyglot-responsibility-split.md).

## 6. Key flows

- **Telemetry pipeline:** [data-architecture.md §3](data-architecture.md#3-telemetry-pipeline).
- **Disconnection and recovery (the MVP demo):** [event-architecture.md §6](event-architecture.md#6-flow-disconnection-and-recovery).
- **Teleoperation:** [robotics-integration.md §4](robotics-integration.md#4-control-plane-and-simulated-safety-controller-phase-4).
- **Mission lifecycle:** [domain-model.md](domain-model.md#5-mission-state-machine-phase-4).

## 7. Deployment

```mermaid
flowchart LR
  subgraph Host["Windows 11 host (dev)"]
    NEST[NestJS: pnpm dev]
    VITE[Vite dev server]
    PY[simulator + worker: uv run]
  end
  subgraph DD["Docker Desktop (WSL2)"]
    PGc[(postgres)]
    Kc[(kafka KRaft)]
    Rc[(redis)]
    Mc[(mongo)]
    OBS["profile observability (P8)<br/>prometheus · grafana · ELK"]
  end
  NEST & PY --> Kc
  NEST --> PGc & Rc
  PY --> Rc & Mc
```

- **Dev (Phase 1+):** apps run on the host for fast reloads, and only the infrastructure runs in containers. Ports are bound to `127.0.0.1`.
- **E2E/demo:** `compose --profile app` runs everything in containers.
- **AWS (Phase 8, proposed, needs cost approval):** one EC2 server with k3s and the same Helm chart, provisioned with Terraform and paused between demos ([ADR-0025](adr/0025-aws-single-server-demo.md)). It replaces the first proposal (ECS Fargate with managed stores), which is always on and costs much more.

## 8. Local environment constraints (inspected 2026-12-06)

| Constraint | Consequence |
|---|---|
| 15.8 GB RAM, 4-core laptop CPU | The MVP infrastructure budget is about 3.5 GB. ELK and Gazebo get their own profiles and never run together. L2 load tests may be bottlenecked by the hardware. |
| Intel UHD GPU only | Isaac Sim is out of scope. Gazebo runs headless or slowly through WSLg. |
| C: has about 34 GB free | Move the Docker Desktop disk image to F: (user action). |
| Python 3.14 is the host default | Services are pinned to 3.12 with uv (ROS 2 Jazzy uses 3.12). |

## 9. Requirements issues and resolutions (Phase 0 analysis)

Other documents refer to these by ID (A1–A11).

| # | Issue in the brief | Resolution |
|---|---|---|
| A1 | §22 puts "basic telemetry ingestion" in Phase 1 but Kafka in Phase 2, while the MVP (§23) needs Kafka. HTTP ingestion would be thrown away. | **Phases re-cut:** Kafka in Phase 1 (thin path), hardening in Phase 2, UI in Phase 3. **MVP = end of Phase 3.** |
| A2 | "Avoid cross-service DB access" vs. the backend needing the latest robot state kept by the worker. | Redis `live:v1:*` is a **published read model**: one writer, a versioned key contract, read-only for the backend. Switch criteria are in [data-architecture.md](data-architecture.md). |
| A3 | "Robot identity verification" vs. the simulator publishing straight to Kafka in the MVP. | MVP: localhost-only Kafka and a trusted simulator (**known limitation**). Target: the Robotics Gateway terminates per-robot auth and is the only robot-facing producer (Phase 6). |
| A4 | The outbox is scheduled for Phase 5, but business events start in Phase 4. | The outbox is introduced with the **first Postgres-backed business event** (Phase 4). The MVP backend publishes no business events. |
| A5 | Pinecone (paid, cloud) vs. "no paid services" for the MVP. | Phase 7 only. A local vector store is the default; Pinecone needs cost approval. |
| A6 | The LLM provider is unspecified. | Decided at the start of Phase 7. The MVP needs no LLM. |
| A7 | The telemetry rate is configurable (it can be low), so liveness can't depend on it. | A separate fixed 1 Hz `robot.heartbeat.received`. |
| A8 | 10k events/s target on a 4-core laptop. | Measure and report the bottlenecks honestly. A cloud run is optional and needs cost approval. |
| A9 | Isaac Sim (Stage D). | Not feasible without an NVIDIA GPU. Future, cloud only. |
| A10 | Camera feeds, but the Stage A simulator has no cameras. | Camera and WebRTC come in Phase 6 (Gazebo virtual camera). |
| A11 | Prisma (TS) and SQLAlchemy/Alembic (Python) both target Postgres. | One schema per owning service and one migration tool per schema. The MVP uses Prisma only. |

## 10. Decisions

All decisions are in the [ADR index](adr/README.md).

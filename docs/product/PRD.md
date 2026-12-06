# Product Requirements Document: RoboFleet AI

> **Status:** Proposed (Phase 0). Last updated 2026-12-06.

## 1. Problem

Industrial sites run mixed fleets of autonomous mobile robots and, increasingly, humanoids. Operators have several problems:
- They lack **one place** to see fleet health, assign work and take manual control safely.
- Robotics engineers dig through scattered telemetry and logs to find out why a robot failed.
- Integrating each new robot platform means a custom pipeline.

## 2. Vision

RoboFleet AI is a centralized operations center that connects operators, robotics engineers and maintenance teams to simulated robots (later to ROS 2 and Gazebo robots) through an event-driven backend. It adds analytics and an AI assistant that *proposes* actions and never executes them. New robot platforms plug in through **standardized adapters** that emit the same versioned events.

## 3. Personas and roles

| Persona | Role (RBAC) | Primary goals |
|---|---|---|
| Fleet operator | `FLEET_OPERATOR` | Monitor robots, assign missions, teleoperate, acknowledge alerts |
| Robotics engineer | `ROBOTICS_ENGINEER` | Investigate failures, inspect historical telemetry, analyze performance |
| Maintenance engineer | `MAINTENANCE_ENGINEER` | Track health trends, battery/motor degradation, plan maintenance |
| Administrator | `ADMIN` | Register robots, manage sites, users and roles |
| Observer | `OBSERVER` | Read-only dashboards |

## 4. Business scenario

A warehouse (`warehouse-1`) runs 5 robots (the MVP) and later 100 to 1,000 robots in load tests. The robots move between locations, transport inventory, inspect equipment, monitor zones, detect obstacles, return to charge, and execute assigned missions.

## 5. Scope by release

| Release | Scope | Phase |
|---|---|---|
| **MVP** | 5 simulated robots, telemetry through Kafka, a Python worker, live state, NestJS APIs, WebSocket, a minimal dashboard, disconnection/recovery demo, integration tests | end of Phase 3 |
| Operations | Missions, teleoperation with leases and a safety controller, incidents and alerts | Phase 4 |
| Platform | Service extraction, outbox, sagas, contract tests | Phase 5 |
| Robotics | ROS 2 bridge, Gazebo warehouse, camera via WebRTC | Phase 6 |
| AI | LangGraph multi-agent assistant, RAG, read-only MCP tools, human-in-the-loop | Phase 7 |
| Production | Observability, load tests, CI/CD, AWS | Phase 8 |

**Non-goals:** physical hardware control, certified safety, multi-tenant SaaS billing, Isaac Sim on the current hardware (no NVIDIA GPU).

## 6. MVP acceptance (from the brief, §23)

1. Local infrastructure starts with one command.
2. Five simulated robots register.
3. Telemetry is generated at a configurable rate.
4. Telemetry is published through Kafka.
5. A Python worker consumes it.
6. Event contracts are validated.
7. Relevant data is persisted.
8. The latest robot state is maintained.
9. Robot information is exposed through NestJS APIs.
10. Live updates stream over WebSocket.
11. Robot status shows in a minimal React dashboard.
12. A robot disconnects and recovers, and the dashboard shows it.
13. Automated integration tests run.

Constraints: it runs locally with **no paid cloud service, no ROS 2, no Isaac Sim and no LLM API**.

## 7. Success metrics (targets)

The first three are proposed SLOs. See [non-functional-requirements.md](non-functional-requirements.md).
- **Freshness:** p95 < 500 ms from a robot emitting data to it appearing in the UI.
- **Disconnect detection:** within 12 s of the robot's last heartbeat.
- **Reproducibility:** the same seed and scenario produce identical telemetry.
- **Portfolio:** every phase has an interview-ready explanation and measured results.

## 8. Portfolio: deliverables mapped to target-role skills

This is mapped against the skill areas in the project brief (§2, §25). It will be tightened against a real job description if one is provided.

| Deliverable | Skill demonstrated |
|---|---|
| Kafka topic design, idempotent consumers, DLQ, outbox, saga | Distributed systems, event-driven design, reliability engineering |
| Telemetry worker + MongoDB time-series + backpressure | High-throughput async Python data pipelines |
| Simulator (sim clock, seeded scenarios, kinematics, REP-103/105 frames) | Robotics fundamentals, reproducible testing |
| Control plane, leases, watchdog, E-stop | Real-time and safety-aware system design |
| ROS 2 gateway, TF2, QoS, Gazebo | ROS 2 and robotics middleware integration |
| NestJS modules → extracted services | Backend architecture, service boundaries |
| React live dashboard, WebSocket conflation, WebRTC | Real-time frontend engineering |
| LangGraph agents, RAG, MCP, human-in-the-loop, evaluations | Agentic AI and Physical AI infrastructure |
| OpenTelemetry, Prometheus/Grafana, k6 results, Terraform/AWS, CI | Observability, performance engineering, cloud and DevOps |

## 9. Related documents

[Functional requirements](functional-requirements.md) · [Non-functional requirements](non-functional-requirements.md) · [System design](../architecture/system-design.md) · [Roadmap](../roadmap/implementation-roadmap.md)

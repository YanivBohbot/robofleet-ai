# Implementation Roadmap

> **Status:** Phase 0 **done**: delivered and all ADRs accepted on 2026-12-06. Phase 1 not started; its plan is [proposed here](phase-1-plan.md). Each phase starts with its own plan and needs approval before work begins.
> **Update 2026-12-10: done at the cut scope.** Everything below the 2026-12-09 update is built, measured and merged (PRs #15 and #16). See the [final report](final-report.md).
>
> **Update 2026-12-09: scope cut (owner decision).** The owner has 2 to 3 more days for the project, not the 31 to 41 work days the full plan needs. What gets built:
> 1. The end of Phase 1: the live state API, plus one script that starts the whole demo on the host. Dockerfiles, the stack smoke test in CI, GHCR images and release-please are cut.
> 2. A thin Phase 3 dashboard: login, fleet table, warehouse map, and polling of `/robots/live` instead of the WebSocket gateway.
> 3. A compact Phase 7 assistant: one read-only fleet agent with no RAG, no multi-agent supervisor and no MCP; it refuses motion commands.
>
> **Update 2026-12-13: Strands fleet agent (owner decision, [ADR-0017](../architecture/adr/0017-strands-agents-on-bedrock.md)).** Step A1 is **Implemented** (unit-tested, live-checked on Bedrock with faked data sources, and the Testcontainers integration tests passed on 2026-12-13; the live smoke on the real stack and the eval are not yet run) in [`services/fleet-agent`](../../services/fleet-agent/README.md): Strands Agents on Amazon Bedrock (Nova Lite). It serves the dashboard's chat contract (`POST /assistant/v1/chat` on 8100), with backend GET tools plus a SQL tool (its own `fleet_agent` schema, fictional demo rows) and a Kafka telemetry-trend tool, all read-only.
>
> **Update 2026-12-14 (owner decision): the fleet agent is THE assistant.** The LangChain/OpenAI assistant (`services/ai-assistant`, ADR-0016) is removed; `pnpm demo` starts the fleet agent instead. Reasons: the owner learns agent development with Strands, and the old service's `orjson` dependency had unfixed advisories that failed CI's `pip-audit` (details in ADR-0017). The LangGraph supervisor plan of Phase 7 is replaced by ADR-0017 and stays unbuilt.
>
> **Update 2026-12-16: Kubernetes plan (Proposed).** The owner wants to learn a production-like deployment. [ADR-0021](../architecture/adr/0021-local-kubernetes-deployment.md) proposes a local kind cluster; the steps, and what each remaining phase would add and how it would plug in later, are in the [Kubernetes plan](kubernetes-plan.md).
>
> **Update 2026-12-28: missions and emergency stop (owner decision of 2026-12-27, [ADR-0026](../architecture/adr/0026-robot-command-channel.md)).** A first part of Phase 4 is **Implemented** and was run on the real stack: the direct robot command channel, the simulated emergency stop with its reset, missions to one point, and their controls in the dashboard with larger maps. Measured on the dev machine: 20 emergency stops, from the request to the robot's confirmation, median 11.5 ms and maximum 35.7 ms (target: under 300 ms). Manual driving followed ([ADR-0027](../architecture/adr/0027-manual-driving.md)): the 300 ms watchdog, the backend routes and the dashboard panel are **Implemented** (2026-12-29). Who drives is kept in the backend's memory, not in a stored lease. Still Proposed in Phase 4: reassignment, the outbox and the `mission.*` and `command.*` Kafka events, incidents and alerts.
>
> The rest of Phases 4, 5, 6 and 8, and everything cut above, **stay Proposed**: designed (docs, ADRs, contracts) but not implemented. The simulator-restart freeze (P2-09) is fixed on 2026-12-14 ([ADR-0018](../architecture/adr/0018-producer-boot-epoch.md), producer boot epoch): a restarted simulator updates the live state at once. The demo still resets the `live:v1` keys before it starts, for a clean slate.
>
> **Change from the original brief (§22), decision A1 (see [system-design §9](../architecture/system-design.md#9-requirements-issues-and-resolutions-phase-0-analysis)):** Kafka arrives in Phase 1, so there is no throwaway HTTP ingestion. The **MVP is reached at the end of Phase 3.**

## Dependency graph

```mermaid
flowchart LR
  P0[0 Architecture - done] --> P1[1 Foundation]
  P1 --> P2[2 Event hardening]
  P2 --> P3["3 Dashboard = MVP"]
  P3 --> P4[4 Missions and control]
  P4 --> P5[5 Service extraction]
  P4 --> P6[6 ROS 2 / Gazebo]
  P2 --> P7[7 Agentic AI]
  P4 --> P7
  P1 -. progressive .-> P8[8 Production engineering]
```

## Phases

| Phase | Goal | Key deliverables | Exit criteria (verified by tests that were actually run) |
|---|---|---|---|
| **0** (done) | Architecture | PRD, FR/NFR, system/domain/data/event/security/robotics/AI docs, 13 ADRs, OpenAPI, AsyncAPI, JSON Schemas + fixtures, CLAUDE.md, subagents, backlog | User approval |
| **1** | Foundation: thin telemetry path | **Day-1 spike: Kafka clients (ADR-0013)**; monorepo scaffold; compose (Postgres, Kafka KRaft, Redis); NestJS `auth`, `fleet`, `live-state`, `health`; Prisma schemas; contracts codegen + cross-language fixture tests; simulator (SimClock, seeds, 5 robots, KafkaSink); telemetry-worker → Redis live state; CI (lint + unit + contract) | 5 robots registered; `GET /robots/live` changes over time; determinism test passes; CI green |
| **2** | Event hardening | MongoDB time-series history with batching; dedupe; DLQ + backoff; pause/resume backpressure; event-time liveness monitor → `robot.lifecycle.v1`; backend lifecycle consumer; Testcontainers integration tests; DLQ replay script | Duplicate replay, poison → DLQ, disconnect/recover and worker-restart-no-flap tests pass |
| **3** | Dashboard: **MVP** | React + Vite app (fleet table, robot detail, SVG warehouse map, live charts); WebSocket gateway with conflation; Playwright smoke; `tests/e2e` covering all 13 MVP steps | `pnpm test:e2e` demonstrates PRD §6 end to end |
| **4** | Missions and control | Mission and command state machines; capability checks; transactional outbox; control leases; robot command channel (ADR at phase start); safety controller (watchdog, limits, E-stop); teleop console; deterministic incident rules + alerts | Watchdog stops the robot with backend + Kafka killed; replay/expiry rejected; mission interruption → reassignment works |
| **5** | Service extraction | Extract Control (then Realtime, Notification, …) per the criteria below; API gateway; OIDC; service auth; contract tests between services; timeouts and circuit breakers on sync calls | Extracted service deploys independently with its own schema and credentials; contract tests run in CI |
| **6** | Robotics | ROS 2 lessons (nodes, topics, services, actions, QoS, TF2); Robotics Gateway (rclpy); Gazebo Harmonic warehouse + TurtleBot; `/cmd_vel` through the control channel; virtual camera → WebRTC | A Gazebo robot appears in the dashboard and obeys teleop, including the safety stop |
| **7** | Agentic AI | LangGraph supervisor + 5 agents; RAG (local vector DB by default); read-only MCP servers; HITL proposals; evaluation datasets | Eval scores reported; unsafe requests refused; proposals need approval |
| **8** | Production engineering | OTel traces; Prometheus/Grafana (lag, latency, throughput, connectivity); ELK profile; k6 L1/L2 load tests; failure injection; security hardening (Kafka ACLs, mTLS); GitHub Actions CD; Terraform + AWS (**cost approval**; proposed: [AWS demo plan](aws-demo-plan.md)) | Measured p50/p95/p99, lag and error rates are published next to the targets |

**Cross-cutting from Phase 1:** structured logs with correlation IDs, CI on every push, an ADR for every new decision, Proposed/Implemented status banners, and interview notes after every task.

## Extraction criteria

A NestJS module becomes its own service only when at least one of these is **demonstrated** (§21 of the brief):
1. It needs independent scaling (a different load profile; for example, WebSocket connections).
2. It needs failure isolation (for example, Control must survive a crash in mission planning).
3. It needs deployment independence (a different release cadence).
4. It has different workload characteristics (latency-critical vs batch).
5. It has clear domain ownership (a separate team or data).

## Risk register

| Risk | Likelihood / impact | Mitigation |
|---|---|---|
| Scope too large for one developer | High / High | Vertical slices; a hard MVP at the end of Phase 3; every phase is shippable on its own |
| Laptop resources (16 GB RAM, 4 cores, C: 34 GB free) | High / Medium | Compose profiles, memory caps, Docker disk on F:, apps run on the host |
| Kafka client maintenance (KafkaJS) and native builds on Windows | Medium / Medium | Day-1 spike in Phase 1 (ADR-0013) |
| Python 3.14 wheel gaps | Medium / Low | Pin 3.12 with uv |
| Windows ↔ container friction (line endings, file watching, paths) | Medium / Medium | `.gitattributes` (LF), host-run dev, Linux CI as the reference |
| ROS 2 / Gazebo on WSL2 with an Intel iGPU | Medium / Medium | Headless Gazebo, a low-poly world, OSRF Docker images |
| Isaac Sim infeasible locally | Certain / Low | Out of scope; cloud GPU only with approval |
| Redis read-model coupling (A2) | Low / Medium | Versioned key contract; documented switch criteria |
| Overstating safety or performance | Medium / High (credibility) | Disclaimers; targets and measurements always kept separate |
| LLM cost and prompt injection | Medium / Medium | Phase 7 only; local or capped models; untrusted-doc handling; read-only tools |
| Invented library APIs or versions | Medium / High | Verify every dependency and API against official docs before use |

## Future extensions (not scheduled)

NVIDIA Isaac Sim (cloud GPU only), humanoid simulation, PyTorch/YOLO computer vision, predictive maintenance, CUDA/TensorRT edge inference.

## Prerequisites to do before Phase 1 (user actions)

- [ ] Start Docker Desktop. Optionally move its disk image to F: (C: has about 34 GB free).
- [ ] Optionally raise the WSL memory limit in `%UserProfile%\.wslconfig` (about 10 GB).
- [ ] Optionally update uv (0.7.19) and git (2.31).
- [ ] Approve the Phase 1 plan, including its dependency list.

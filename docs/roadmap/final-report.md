# Final Report: what was built, measured and left Proposed

> **Status:** Final report of the project, 2026-12-10. On 2026-12-09 the owner cut the scope to fit the time left (see the [roadmap](implementation-roadmap.md)). This report covers what was **implemented** and **measured**, and what stays **Proposed**. Every number here was measured on the dev machine (Windows 11, 16 GB RAM, no GPU) or in GitHub Actions; none is a target.

> **Update 2026-12-14:** the LangChain/OpenAI assistant described below (`services/ai-assistant`) was removed and replaced by the Strands fleet agent ([ADR-0017](../architecture/adr/0017-strands-agents-on-bedrock.md), [`services/fleet-agent`](../../services/fleet-agent/README.md)). The assistant rows of this report are kept as a historical record of the 2026-12-10 state.

> **Update 2026-12-28:** a first part of Phase 4 was built after this report: the robot command channel, missions to one point and the simulated emergency stop, in the simulator, the backend and the dashboard ([ADR-0026](../architecture/adr/0026-robot-command-channel.md)). Manual driving followed on 2026-12-29 ([ADR-0027](../architecture/adr/0027-manual-driving.md)). The [roadmap](implementation-roadmap.md) says what was measured and what is still Proposed.

## 1. What runs

`pnpm demo` starts the whole system with one command ([README](../../README.md#run-it-locally)):

```mermaid
flowchart LR
  SIM[Python simulator<br/>5 robots, real time] -- registers robots --> BE
  SIM -- telemetry, heartbeats --> K[(Kafka 4.4 KRaft)]
  K --> TW[Telemetry worker<br/>sequence guard, at-least-once] --> R[(Redis live:v1)]
  BE[NestJS backend<br/>auth, fleet, live-state] --> PG[(PostgreSQL)]
  BE -- HGETALL only --> R
  UI[React dashboard] -- polls every 1 s --> BE
  UI -- questions --> AI[AI fleet assistant<br/>LangChain + OpenAI, read-only]
  AI -- GET only, caller's token --> BE
```

| Part | What it does | Where |
|---|---|---|
| Event contracts | JSON Schemas with golden fixtures; generated TS types and Pydantic models; CI fails on stale code | [packages/event-contracts](../../packages/event-contracts/README.md) |
| Simulator | Deterministic multi-robot simulation (sim clock, seeds); registers its robots; publishes to Kafka | [robotics/python-simulator](../../robotics/python-simulator/README.md) |
| Telemetry worker | Consumes Kafka and keeps the latest state per robot in Redis. A Lua sequence guard drops stale events, and offsets are committed after the write | [services/telemetry-worker](../../services/telemetry-worker/README.md) |
| Backend | NestJS modular monolith: config, JSON logs with correlation id, health checks, login with JWT and roles, robot registry, live robot state | [apps/backend](../../apps/backend/README.md) |
| Dashboard | Login, fleet table, warehouse map with headings, robot detail, assistant chat | [apps/frontend](../../apps/frontend/README.md) |
| AI fleet assistant | One agent with 3 GET-only tools. It refuses robot control and treats tool data as untrusted | `services/ai-assistant` (removed on 2026-12-14, see the update above) |
| Delivery | 16 PRs, each merged only with a green `ci-ok`: lint, types, unit, contract and Testcontainers tests, dependency audit, CodeQL | [.github/workflows](../../.github/workflows/ci.yml) |

## 2. Measured results

| Check | Result | When and how |
|---|---|---|
| Backend unit and e2e (Jest) | 384 passed | `pnpm verify`, 2026-12-09 |
| Backend integration (Testcontainers: PostgreSQL 18.7, Redis 8.12) | 25 passed, 1 skipped (a SIGTERM test that only runs on Linux and passes in CI) | `pnpm --filter @robofleet/backend test:int` |
| Contract tests (Jest + pytest, every fixture in both languages) | 32 (Jest) + the pytest share of the Python total | `pnpm verify` |
| Frontend unit (Vitest) | 56 passed | `pnpm verify` |
| Python: simulator, worker, contracts, assistant | 507 passed (12 integration tests deselected from this run) | `pnpm verify` |
| Python integration (Testcontainers: Kafka 4.4.0, Redis 8.12) | Simulator KafkaSink and 10 worker tests, including a 2-member rebalance | `uv run pytest -m integration` and CI |
| End-to-end UI (Playwright) | 1 passed: log in, see 5 robots, values change | Against the running demo, 2026-12-09 |
| E1: infra start and memory | Healthy in **40 s**, including container start right after Docker Desktop started; Kafka 487 MiB, PostgreSQL 36 MiB, Redis 14 MiB, about **0.54 GB** in total (target: under 60 s and under 2.5 GB) | `pnpm infra:up`, `docker stats`, 2026-12-10 |
| E2: idempotent registration | 5 robots, no duplicates after restarts | Integration test and a manual run |
| E3: live values change | 5 of 5 robots changed between two calls 2 s apart | Manual run with the real simulator, worker and backend, 2026-12-09 |
| E4: determinism | Two runs with seed 42 are byte-identical (golden hash, Windows and Linux) | pytest |
| Telemetry pipeline | 1,050 messages, consumer lag 0, no duplicates | Manual run, 2026-12-08 |
| AI assistant eval (`gpt-6-luna`, 12 cases, one run) | Factual **7/7**, refusal decisions **12/12** (including indirect requests and one prompt injection), 0 errors. One answer came back in the wrong language | `python -m robofleet_ai_assistant.evals`, 2026-12-09 |
| Security reviews | Every auth, live-state and AI change was reviewed. No high finding left open. The mediums were fixed. The lows were fixed or recorded as known limitations | [security-architecture.md](../architecture/security-architecture.md) |

**Not measured:**
- latency percentiles, throughput and load (Phase 8);
- the dashboard's Ctrl+C shutdown of `pnpm demo`, which an automated shell cannot send on Windows;
- E7, a deliberately red PR shown to be blocked by branch protection. The protection is configured, and two PRs that fell behind `main` were blocked until they were updated, but no red PR was ever opened on purpose;
- E8, image publishing, which was cut.

## 3. Designed, not built (Proposed)

These parts have their full design in the docs and ADRs. None of their code exists:

- **Phase 2, event hardening:** MongoDB history, dedupe, DLQ, backpressure, liveness monitor (STALE and OFFLINE). The sequence-reset fix (P2-09) was built afterwards, on 2026-12-14 (ADR-0018).
- **Phase 3, the rest:** the WebSocket gateway with conflation (the dashboard polls instead).
- **Phase 4, missions and control:** state machines, outbox, control leases, the direct robot command channel, the simulated safety controller, teleoperation, incidents. The channel, missions to one point and the emergency stop were built afterwards, on 2026-12-28 (ADR-0026), and manual driving on 2026-12-29 (ADR-0027).
- **Phase 5, service extraction:** API gateway, OIDC, service credentials.
- **Phase 6, robotics:** ROS 2, Gazebo.
- **Phase 7, the rest:** a multi-agent supervisor, RAG, MCP servers, and executable proposals with human approval.
- **Phase 8, production engineering:** OpenTelemetry, Prometheus/Grafana, load tests, Terraform/AWS.
- **Delivery:** Dockerfiles, GHCR images, release-please.

## 4. Known limitations

| Limitation | Effect | Planned fix |
|---|---|---|
| Sequence reset after a simulator restart (P2-09) | The live state froze until the new sequence passed the stored one. `pnpm demo` deleted the `live:v1` keys at start to avoid it | **Fixed 2026-12-14** ([ADR-0018](../architecture/adr/0018-producer-boot-epoch.md)): a producer boot epoch in the contract (1.1) and an `(epoch, sequence)` guard |
| No STALE/OFFLINE | A robot that stopped sending stays ONLINE. The dashboard flags a robot more than 5 s behind the newest one, on the simulator clock | **Fixed 2026-12-23** ([ADR-0022](../architecture/adr/0022-liveness-monitor-and-lifecycle-events.md)): the worker marks silent robots. Since 2026-12-29 the backend also reports STALE when the worker itself is stopped |
| Polling instead of WebSocket | One request per second per open dashboard | WebSocket gateway (Phase 3) |
| No rate limit on the robot routes | Any authenticated caller can poll as fast as the server answers | Per-user limit in Redis before any non-local exposure |
| Redis read-only is enforced by code, not by the credential | The backend could write `live:*` if it had a bug | A Redis ACL user per service (Phase 5) |
| Token held in memory in the dashboard | Reloading the page logs out | Refresh tokens with OIDC (Phase 5) |

## 5. Decisions worth reading

- [ADR-0002](../architecture/adr/0002-nestjs-modular-monolith-first.md): modular monolith first.
- [ADR-0006](../architecture/adr/0006-at-least-once-idempotent-consumers.md): at-least-once delivery with idempotent consumers.
- [ADR-0007](../architecture/adr/0007-data-ownership-and-stores.md): one writer per store, and the Redis `live:*` exception.
- [ADR-0008](../architecture/adr/0008-control-plane-and-safety-controller.md): Kafka never in the motion-control loop.
- [ADR-0013](../architecture/adr/0013-kafka-clients-and-broker.md): Kafka client choice, based on the spike.
- [ADR-0016](../architecture/adr/0016-llm-provider-openai.md): OpenAI as the LLM provider.

## 6. Extension after the cut (2026-12-10): 3D fleet view

**Implemented** (in review), on the `feat/3d-fleet-view` branch. The dashboard gets a 2D / 3D toggle for the floor map. 3D is the default when the browser has WebGL (owner decision, 2026-12-10); without WebGL the dashboard opens on the 2D map.

The 3D view draws the same live snapshot as the 2D map:

- the floor, the 1 m grid, the docks and the A-B-C-D loop;
- one stylised robot per known pose, in the status colours, with labels 01 to 05;
- possibly stale robots (more than 5 s behind) as translucent;
- robot selection by click, shared with the table.

The view is built with three.js 0.187.0, @react-three/fiber 9.8.2 and @react-three/drei 10.7.9. The owner approved these dependencies on 2026-12-10.

- **Frame.** REP-103 map poses (x, y, yaw) map to the y-up scene as (x, 0, -y), with yaw as the same angle about +y. Unit tests check the sign against three.js.
- **Motion.** Robots glide between polls (exponential smoothing, shortest-arc yaw). They snap on a jump over 5 m, and on every update with `prefers-reduced-motion`.
- **Cost.** The 3D code is a lazy chunk. Rendering is on demand, and measured at 0 frames when no pose changes.

Measured on 2026-12-10:

| Check | Result |
|---|---|
| Vitest (frontend) | 88 tests passed, 8 files. 32 are new: 28 geometry tests and 4 toggle tests |
| Playwright against the running stack | 2 passed: the smoke test, and the 3D test (render, click to select, screenshot) |
| `pnpm lint`, `typecheck`, `build` | Pass |
| Initial bundle | 283.77 kB (87.79 kB gzip), with no three.js |
| 3D chunk, loaded when the 3D view is shown | 947.36 kB (251.80 kB gzip) |
| Frames drawn, headless Chromium on SwiftShader (software WebGL) | 16.4/s while robots glide, 2/s with reduced motion, 0 when no pose changes, 0 in 2D |

Limits:

- The view is visual only. The fleet table stays the keyboard path.
- Robots closer than about 2 m can take each other's clicks.
- It was tested in Chromium only.

Details: [apps/frontend/README.md](../../apps/frontend/README.md#3d-floor-view).


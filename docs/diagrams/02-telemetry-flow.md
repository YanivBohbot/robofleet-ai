# 02. Telemetry flow: one measurement from simulated robot to screen

The simulator advances on its own clock (50 ms steps) and emits telemetry at 2 Hz and a heartbeat at 1 Hz per robot, each with a per-robot `sequence` that grows by one. It publishes to `robot.telemetry.v1` with the robot id as the key, so one robot's events stay in order on one partition. The telemetry worker (group `telemetry-ingest`) validates each record and applies it to Redis with an atomic Lua script that writes only when the sequence is newer than the stored `last_sequence`. It commits Kafka offsets only after the write. Delivery is therefore at-least-once: a replay is a harmless no-op. On the read side, the dashboard polls `GET /api/v1/robots/live` every second with TanStack Query. The backend lists the registered robots, reads their hashes read-only, and the dashboard draws them on the 2D map or 3D floor view.

![Telemetry flow from simulator to dashboard](./02-telemetry-flow.svg)

Interactive viewer (download the HTML and open it in a browser; GitHub shows it as source): [02-telemetry-flow.html](./02-telemetry-flow.html)

```mermaid
sequenceDiagram
  autonumber
  participant SIM as Simulator
  participant K as Kafka robot.telemetry.v1
  participant W as Telemetry worker
  participant R as Redis live v1 hashes
  participant PG as PostgreSQL fleet.robots
  participant BE as NestJS backend
  participant UI as Dashboard
  participant U as User
  SIM->>K: produce telemetry, key robot_id, acks=all
  K->>W: poll batch, group telemetry-ingest
  W->>R: Lua script, write only if sequence is greater than last_sequence
  R-->>W: applied, or stale which is a no-op
  W->>K: commit offsets after the write
  UI->>BE: GET /api/v1/robots/live with Bearer JWT, every 1000 ms
  BE->>PG: list registered robot ids
  PG-->>BE: ids
  BE->>R: HGETALL per robot, pipelined, read-only
  R-->>BE: live hashes
  BE-->>UI: 200 snapshot JSON
  UI->>U: render 2D map or 3D view and fleet table
```

## Key facts checked in code

- Redis keys: `live:v1:robot:{robot_id}` (hash) and `live:v1:last_seen` (sorted set, heartbeats only, `ZADD GT`).
- Sequence guard: compared inside the Lua script, so a redelivered or out-of-order record can never roll the state back.
- Commits: every 100 records or 1 s (defaults), plus on shutdown and on partition revoke. Invalid records, and records a store refuses for good, are logged without their payload and sent to `dlq.telemetry-ingest` (Phase 2 step H4); the offset is committed after the DLQ confirms delivery.
- Poll: `refetchInterval` 1000 ms; no polling while the browser tab is hidden. A registered robot without a usable hash is shown as `UNKNOWN`.
- Single writer: only the worker writes `live:v1:*`; the backend reads it read-only (ADR-0007 exception).

## Status

| Element | Status |
|---|---|
| Every step drawn above | Implemented |
| WebSocket push instead of polling (ADR-0010) | Proposed |
| MongoDB history (Phase 2 steps H1, H2) and dedupe by event id (step H3): see [data-architecture.md](../architecture/data-architecture.md) | Implemented (not drawn above) |
| DLQ, error classification and jittered backoff (Phase 2 step H4): see [event-architecture.md §5](../architecture/event-architecture.md#5-failures-retries-and-the-dlq) | Implemented (not drawn above) |
| Liveness monitor, STALE and OFFLINE in the live hash (Phase 2 step H5, [ADR-0022](../architecture/adr/0022-liveness-monitor-and-lifecycle-events.md)): after each batch, the worker reads `live:v1:last_seen` and moves silent robots forward with a compare-and-set script, judged on event time | Implemented (not drawn above) |
| Lifecycle events on `robot.lifecycle.v1` (Phase 2 step H6) | Proposed |
| Known limitation: a restarted simulator restarts its sequence at 0, so the guard ignores it until it passes the old value. `pnpm demo` deletes the `live:v1:*` keys before it starts the simulator | Documented limitation (backlog P2-09) |

## Source of truth

- [robotics/python-simulator/src/robofleet_simulator/engine.py](../../robotics/python-simulator/src/robofleet_simulator/engine.py), [events.py](../../robotics/python-simulator/src/robofleet_simulator/events.py), [clock.py](../../robotics/python-simulator/src/robofleet_simulator/clock.py), [kafka_sink.py](../../robotics/python-simulator/src/robofleet_simulator/kafka_sink.py), [scenarios/warehouse-1.yaml](../../robotics/python-simulator/scenarios/warehouse-1.yaml)
- [infrastructure/compose/compose.yaml](../../infrastructure/compose/compose.yaml) (topic creation in `kafka-init`)
- [services/telemetry-worker/src/robofleet_telemetry_worker/application.py](../../services/telemetry-worker/src/robofleet_telemetry_worker/application.py), [kafka_consumer.py](../../services/telemetry-worker/src/robofleet_telemetry_worker/kafka_consumer.py), [redis_store.py](../../services/telemetry-worker/src/robofleet_telemetry_worker/redis_store.py), [config.py](../../services/telemetry-worker/src/robofleet_telemetry_worker/config.py)
- [apps/backend/src/modules/live-state/application/live-state.service.ts](../../apps/backend/src/modules/live-state/application/live-state.service.ts), [redis-live-state.reader.ts](../../apps/backend/src/modules/live-state/adapters/redis-live-state.reader.ts), [live-state.controller.ts](../../apps/backend/src/modules/live-state/adapters/http/live-state.controller.ts), [wiring/fleet-registered-robots.ts](../../apps/backend/src/wiring/fleet-registered-robots.ts)
- [apps/frontend/src/fleet/useLiveSnapshot.ts](../../apps/frontend/src/fleet/useLiveSnapshot.ts), [FloorView.tsx](../../apps/frontend/src/fleet/FloorView.tsx)
- [scripts/demo.mjs](../../scripts/demo.mjs) (live state reset), [data-architecture.md](../architecture/data-architecture.md)

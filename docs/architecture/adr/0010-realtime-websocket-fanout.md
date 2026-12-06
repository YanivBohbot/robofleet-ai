# ADR-0010: Real-time fan-out over WebSocket with per-instance broadcast consumers and conflation

- **Status:** Accepted (2026-12-06)
- **Date:** 2026-12-06
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 3

## Context and problem
Browsers need live robot state at a human-usable rate. Telemetry arrives at up to 10–20 Hz per robot. Any backend instance must be able to serve the whole fleet.

## Decision
- A NestJS WebSocket gateway (candidate **Socket.IO** for rooms and reconnection; raw `ws` is the alternative; decided in Phase 3).
- Each backend instance consumes telemetry and lifecycle with an **instance-unique consumer group** (broadcast), starting at `latest`.
- **Conflation:** keep the latest value per robot and flush at 2–5 Hz. Lifecycle events are sent immediately.
- The initial snapshot comes from `GET /robots/live` (Redis read model), then deltas over WebSocket.
- Frontend: TanStack Query for server state, Zustand for the live stream and UI state.

## Alternatives
- **SSE:** simpler and one-way, but teleop later needs bidirectional messages.
- **Polling:** wasteful and stale.
- **Redis pub/sub from the worker:** couples the worker to UI concerns.
- **A shared consumer group + Socket.IO Redis adapter:** works, but it's more moving parts at this scale.

## Consequences
- **Pros:** UI load is independent of the telemetry rate; horizontal scaling works.
- **Cons:** each instance reads the full topic (N× read load).
- **Risks:** slow clients. Mitigated by dropping stale frames per client (latest-wins).

## Acceptance criteria
With 5 robots at 10 Hz, a client receives at most 5 state messages/s per robot. A reconnect restores the snapshot. Lifecycle changes arrive within the freshness SLO.

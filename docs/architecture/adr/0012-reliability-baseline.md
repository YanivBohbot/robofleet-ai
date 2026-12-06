# ADR-0012: Reliability baseline: graceful shutdown, health, event-time liveness

- **Status:** Accepted (2026-12-06)
- **Date:** 2026-12-06
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 1 (shutdown, health), Phase 2 (liveness monitor)

## Context and problem
Containers restart constantly. Without graceful shutdown we lose in-flight batches. Without readiness we route traffic to services that aren't ready. A naive wall-clock liveness monitor marks **the whole fleet OFFLINE** whenever the worker restarts or lags, and the fleet then flaps back ONLINE.

## Decision
- **Shutdown:** on SIGTERM, stop polling, flush the in-flight batch, commit offsets, then close the clients. Docker `stop_grace_period` is greater than the maximum flush time.
- **Health:** NestJS `/health/live` and `/health/ready` (candidate `@nestjs/terminus`; checks Postgres, Redis, Kafka). The worker has **no HTTP server**: it touches a heartbeat file that the Docker healthcheck checks. A metrics port is added in Phase 8 for Prometheus.
- **Compose** uses `depends_on: condition: service_healthy`.
- **Correlation IDs:** HTTP header → envelope → structured JSON logs, from Phase 1.
- **Event-time liveness:**
  - Staleness = **watermark − last heartbeat `occurred_at`**, where the watermark is the newest `occurred_at` processed (global per instance in the MVP; per partition before scaling out).
  - Transitions are suppressed until consumer lag is about 0 after start or rebalance.
  - A wall-clock fallback is used only when lag is about 0, to catch the case where every robot on a partition goes silent.
  - With several instances, the monitor covers only owned partitions, or a single leader is elected with a Redis lock.

## Alternatives
- **An HTTP health server in the worker:** extra surface the brief discourages.
- **Kubernetes-only probes:** we aren't on Kubernetes.
- **Redis key-expiry notifications for liveness:** best-effort delivery, unreliable.

## Consequences
- **Pros:** cheap; works in compose and later on ECS/Kubernetes; no false fleet-wide outages.
- **Cons:** the heartbeat file is invisible to remote monitoring until Phase 8; the watermark logic is subtle and needs tests.
- **Risks:** clock skew between robots. Simulated robots share the sim clock. Real robots need NTP/PTP, which is noted for Phase 6.

## Acceptance criteria
`docker compose restart telemetry-worker` during a run produces **no** OFFLINE flaps and no lost or duplicated lifecycle rows. The `network_drop` scenario triggers exactly one disconnected/connected pair.

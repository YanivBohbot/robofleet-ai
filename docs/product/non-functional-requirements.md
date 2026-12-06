# Non-Functional Requirements

> **Status:** Proposed (Phase 0). **Every number here is a target, not a measurement.** Measured results go in `docs/testing/benchmarks/` (Phase 8) and stay separate from targets.

## NFR-PERF: Performance and scalability

| ID | Requirement |
|---|---|
| NFR-PERF-01 | Functional baseline: 5 robots, configurable telemetry rate, several concurrent operators. |
| NFR-PERF-02 | Load scenario L1: 100 robots × 10 Hz = **1,000 events/s** sustained for 15 min. |
| NFR-PERF-03 | Load scenario L2: 1,000 robots × 10 Hz = **10,000 events/s**. This may exceed the 4-core dev laptop; report the bottlenecks honestly. |
| NFR-PERF-04 | Measure throughput, p50/p95/p99 latency, consumer lag, error rate, CPU/RAM, and recovery time after a failure. |

## NFR-REL: Reliability

| ID | Requirement |
|---|---|
| NFR-REL-01 | At-least-once delivery. Idempotent consumers. No loss of committed events when a consumer restarts. |
| NFR-REL-02 | Poison messages never block a partition (DLQ). |
| NFR-REL-03 | Graceful shutdown on SIGTERM: finish the in-flight batch and commit offsets. |
| NFR-REL-04 | Liveness/readiness checks for every long-running process. |
| NFR-REL-05 | A worker restart must not make the whole fleet flap OFFLINE (event-time liveness, ADR-0012). |
| NFR-REL-06 | Control safety does not depend on Kafka, the backend or the network (ADR-0008). |

## NFR-SEC: Security

See [security-architecture.md](../architecture/security-architecture.md). Summary: authN on everything but health, RBAC, input validation, rate limiting, secrets only in env/secret stores, audit logs, replay-protected commands, untrusted handling of AI inputs.

## NFR-OBS: Observability

Structured JSON logs carrying `correlation_id` (Phase 1). Then traces (OTel), metrics (Prometheus) and dashboards (Grafana); consumer lag, API latency/errors, connectivity and throughput panels (Phase 8).

## NFR-MAINT: Maintainability

Strict typing in both languages. Contracts first. Modular monolith boundaries are enforced by lint. Every architectural decision has an ADR. CI runs lint, unit and contract tests on every push.

## NFR-PORT: Portability and local development

The MVP runs on Windows 11 + Docker Desktop (WSL2) with 16 GB RAM. The MVP infrastructure memory budget is about 3.5 GB (target). Heavy stacks (ELK, Gazebo) sit behind compose profiles.

## Proposed SLIs and SLOs (targets)

| SLI | Definition | Proposed SLO |
|---|---|---|
| UI freshness | time from `occurred_at` to the browser render event | p95 < 500 ms (5 robots, local) |
| Disconnect detection | time from the last heartbeat `occurred_at` to the `robot.disconnected` event | ≤ OFFLINE timeout + 2 s |
| Ingest lag | `telemetry-ingest` consumer group lag, in seconds | < 1 s at 1,000 events/s |
| REST latency | server-side request duration | p95 < 200 ms |
| Ingest error rate | DLQ records / consumed records | < 0.1% (excluding injected faults) |
| Command ack latency (Phase 4) | from command accepted to robot ack | p95 < 250 ms local |
| Availability (Phase 8) | successful health probes / total | 99.5% (demo environment) |

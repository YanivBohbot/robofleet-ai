# Architecture Decision Records

> Format: lightweight MADR. A new or changed decision gets a new ADR. Superseded ADRs stay, marked `Superseded by ADR-XXXX`.
> ADR-0001 to ADR-0013 were **Accepted** by the owner on 2026-12-06; ADR-0015 was accepted the same day during Phase 1 planning; ADR-0014 was accepted with the Phase 1 plan and confirmed by the spike. A later change needs a new ADR that supersedes the old one. **Status** is the decision status. **Implementation** says when the decision becomes real code. As of 2026-12-06 nothing is implemented except the event contracts (ADR-0005, Phase 0).

| ADR | Decision | Status | Implementation |
|---|---|---|---|
| [0001](0001-monorepo-pnpm-uv.md) | Monorepo with pnpm workspaces and a uv workspace | Accepted | Phase 1 (scaffold) |
| [0002](0002-nestjs-modular-monolith-first.md) | Start with a NestJS modular monolith | Accepted | Phase 1 |
| [0003](0003-polyglot-responsibility-split.md) | Polyglot split: TypeScript for business state, Python for data and robots | Accepted | Phases 1+ |
| [0004](0004-kafka-topics-and-event-envelope.md) | Kafka topic design and versioned event envelope | Accepted | Phase 1 (telemetry), 2 (lifecycle), 4 (others) |
| [0005](0005-json-schema-contracts-and-codegen.md) | Contracts as JSON Schema with code generation for TS and Python | Accepted | Phase 0 (schemas, fixtures), Phase 1 (codegen + CI) |
| [0006](0006-at-least-once-idempotent-consumers.md) | At-least-once delivery with idempotent consumers, retries and DLQ | Accepted; amended 2026-12-22 (D4: halt on retry exhaustion, DLQ only for record-caused errors) | Phase 1 (commit after processing), Phase 2 (dedupe H3, DLQ and jittered retries H4: implemented) |
| [0007](0007-data-ownership-and-stores.md) | Data ownership: one writer per store; PostgreSQL, MongoDB, Redis roles | Accepted | Phase 1 (Postgres, Redis), Phase 2 (MongoDB) |
| [0008](0008-control-plane-and-safety-controller.md) | Separate control plane with a local simulated safety controller | Accepted (channel technology decided at Phase 4 start) | Phase 4 |
| [0009](0009-simulation-strategy-and-robot-adapter.md) | Python simulator first, with ROS-compatible conventions and an adapter port | Accepted | Phase 1 (core), Phase 4 (missions, safety), Phase 6 (ROS 2 / Gazebo) |
| [0010](0010-realtime-websocket-fanout.md) | Real-time fan-out over WebSocket with per-instance broadcast consumers and conflation | Accepted | Phase 3 |
| [0011](0011-security-model.md) | Security model: minimal JWT + RBAC now, OIDC and mTLS later | Accepted | Phase 1 (baseline), 4 (commands), 5 (OIDC, service auth), 8 (Kafka ACLs) |
| [0012](0012-reliability-baseline.md) | Reliability baseline: graceful shutdown, health, event-time liveness | Accepted | Phase 1 (shutdown, health), Phase 2 (liveness monitor: STALE/OFFLINE in Redis implemented in step H5, see ADR-0022; lifecycle events H6, proposed) |
| [0013](0013-kafka-clients-and-broker.md) | Kafka broker and client libraries | Accepted; confirmed by the Phase 1 spike (2026-12-06) | Phase 1 |
| [0014](0014-toolchain-version-pins.md) | Toolchain pins: TypeScript 6.0.3, Prisma 7.10.1 (and its NestJS settings) | Accepted | Phase 1 |
| [0015](0015-ci-cd-and-delivery-workflow.md) | CI/CD: trunk-based PRs, protected `main`, CI gates, images to GHCR, release automation | Accepted | Phase 1 |
| [0016](0016-llm-provider-openai.md) | LLM provider for the fleet assistant: OpenAI (`gpt-6-luna` by default) | Accepted (owner, 2026-12-09); superseded by ADR-0017; implementation removed 2026-12-14 | Phase 7 (compact scope, `services/ai-assistant`, removed) |
| [0017](0017-strands-agents-on-bedrock.md) | Strands Agents on Amazon Bedrock (Nova Lite) for the agentic layer | Accepted (owner, 2026-12-13); the dashboard's assistant since 2026-12-14 | Phase 7, step A1 (`services/fleet-agent`) |
| [0018](0018-producer-boot-epoch.md) | Producer boot epoch in telemetry and heartbeats (contract 1.1) and an `(epoch, sequence)` guard for `live:v1` | Accepted (owner, 2026-12-14) | Backlog P2-09 |
| [0019](0019-mcp-tool-sources-and-session-memory.md) | Fleet agent: server-side session memory (SnapshotSessionManager on LocalFileStorage) and the official MongoDB MCP server (read-only) | Accepted (owner, 2026-12-14) | Phase 7, step A2 (`services/fleet-agent`) |
| [0020](0020-maintenance-proposals-human-approval.md) | Fleet agent: maintenance work-order proposals, written only after a human approves (Strands interrupts, INSERT-only role) | Accepted (owner, 2026-12-15) | Phase 7, step B (`services/fleet-agent`) |
| [0021](0021-local-kubernetes-deployment.md) | Deploy the platform to a local kind cluster, packaged as our own Helm chart; Gateway API entry point; the fleet agent gets an in-cluster mode guarded by a NetworkPolicy | Accepted (owner, 2026-12-16) | Phase 8 subset, steps K0 to K6; K0 to K6 implemented; the K6 NetworkPolicies are in the chart but not enforced by kindnet on this laptop (owner decision "option 3", 2026-12-17); a real Bedrock answer not verified ([plan](../../roadmap/kubernetes-plan.md)) |
| [0022](0022-liveness-monitor-and-lifecycle-events.md) | Liveness monitor in the telemetry worker (event-time watermark reset by the boot epoch, lag gate, owned partitions, compare-and-set in Redis, worker `Recreate`) and lifecycle event emission | Proposed (written in Phase 2 step H5, 2026-12-23; completed in H6) | Phase 2: STALE/OFFLINE in Redis implemented (H5); lifecycle events proposed (H6) |
| [0023](0023-live-progress-streaming.md) | Live progress streaming for the fleet agent: `POST /assistant/v1/chat/stream` (SSE), allow-listed tool events, one `final` equal to the JSON body, no answer text, cooperative cancel on disconnect, 404-only fallback | Proposed (2026-12-24) | Phase 7: implemented on the branch, proxy and live checks pending |
| [0024](0024-user-display-preferences.md) | Fleet agent: a tool that saves the user's own display preferences (answer length, language) without approval, offered only when code finds the request in the user's message | Proposed (2026-12-25) | Phase 7: implemented on the branch, live check pending |
| [0025](0025-aws-single-server-demo.md) | Run the AWS demo on one EC2 server with k3s and the same Helm chart, paused between demos; access through an SSM tunnel; deploy and roll back by commit SHA | Paused by the owner (2026-12-27, running cost) | Phase 8, steps A1 to A6 of the [AWS demo plan](../../roadmap/aws-demo-plan.md) |
| [0026](0026-robot-command-channel.md) | Robot command channel over WebSocket, opened by the simulator; missions and emergency stop first; the robot has the last word; commands stored in PostgreSQL | Accepted (owner, 2026-12-27) | Phase 4 (subset) |
| [0027](0027-manual-driving.md) | Manual driving: control through normal commands, motion through a light `drive` message; the robot stops after 300 ms without a valid order and waits after 5 s; who drives is kept in the backend's memory, not in a PostgreSQL lease | Accepted (owner, 2026-12-28) | Phase 4 (subset): contracts and simulator implemented; backend and dashboard proposed |

## Template

```markdown
# ADR-NNNN: Title
- **Status:** Proposed | Accepted | Rejected | Superseded by ADR-XXXX
- **Date:** YYYY-MM-DD
- **Implementation:** Phase N

## Context and problem
## Decision
## Alternatives
## Consequences (Pros / Cons / Risks)
## Acceptance criteria
```

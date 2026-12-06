# ADR-0003: Polyglot split: TypeScript for business state, Python for data and robots

- **Status:** Accepted (2026-12-06)
- **Date:** 2026-12-06
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phases 1+

## Context and problem
The brief mandates both NestJS and Python. Without a clear split, logic gets duplicated and ownership blurs.

## Decision
- **TypeScript (NestJS)** owns business-state decisions: registry, missions, leases, incidents, RBAC, REST/WebSocket APIs, command authorization, audit, outbox.
- **Python** owns high-volume streams (telemetry validation, persistence, liveness, aggregation), robotics (simulator, ROS 2 bridge), analytics, and AI.
- The two integrate **only** through Kafka events (async) and REST/gRPC (sync). They never share tables.

## Alternatives
- **All TypeScript:** weaker ROS 2, numerics and AI ecosystems.
- **All Python (FastAPI):** misses the NestJS learning goal.
- **Go for ingestion:** an extra language with no learning goal attached.

## Consequences
- **Pros:** each language plays to its ecosystem (rclpy, NumPy/Pandas, LangGraph vs NestJS DI, Prisma, WebSocket gateways).
- **Cons:** two sets of conventions, CI jobs and dependency audits; contracts must be shared.
- **Risks:** validation drift. Mitigated by schema codegen and shared fixtures ([ADR-0005](0005-json-schema-contracts-and-codegen.md)).

## Acceptance criteria
No Postgres table has writers in both languages. Every cross-language message has a schema in `packages/event-contracts`.

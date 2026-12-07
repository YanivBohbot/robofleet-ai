# ADR-0002: Start with a NestJS modular monolith

- **Status:** Accepted (2026-12-06)
- **Date:** 2026-12-06
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 1

## Context and problem
The target has 7 Node services. Building them all on day one means distributed-systems overhead (deploys, network failures, data duplication) before any domain boundary has been validated. It is one developer on a 16 GB laptop.

## Decision
One NestJS application (`apps/backend`) with **strict modules** (`auth`, `fleet`, `live-state`, `realtime`, `health`; later `mission`, `control`, `incident`, `notification`):
- A module exposes application services; its repositories and Prisma models are private.
- Each module owns a Postgres schema.
- Cross-module side effects go through domain events, in-process first and then through the outbox.

Extraction in Phase 5 requires at least one of: independent scaling, failure isolation, deploy independence, a different workload profile, or clear domain ownership. **Control** is the first candidate (latency-sensitive, safety-adjacent).

## Alternatives
- **Microservices from day 1:** realistic, but premature, slow, and resource-heavy.
- **A single module (big ball of mud):** fastest at first, and extraction becomes a rewrite.

## Consequences
- **Pros:** fast iteration, one deploy, refactors are cheap; extraction is mechanical if the boundaries hold.
- **Cons:** a single failure domain and scaling unit until Phase 5.
- **Risks:** boundary erosion. Mitigated by an import-boundary lint rule and per-module schemas.
  - **Implemented (P1-05, 2026-12-07):** `eslint-plugin-boundaries` 7.4.5 in the root `eslint.config.mjs`, default *disallow*. Layers under `apps/backend/src`: `app` (composition root), `config`, `common`, `infrastructure/<name>`, `modules/<name>`. A module may import `config`, `common`, `infrastructure` and its own files, **never another module**. Every file under `src/` must belong to a layer (`no-unknown-files`). A deliberate violation in each direction was checked to fail the lint before the rule was committed.

## Acceptance criteria
Lint fails if one module imports another module's internals. No Prisma model is used outside its owning module.

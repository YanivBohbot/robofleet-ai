# ADR-0007: Data ownership: one writer per store; PostgreSQL, MongoDB, Redis roles

- **Status:** Accepted (2026-12-06)
- **Date:** 2026-12-06
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 1 (Postgres, Redis), Phase 2 (MongoDB)

## Context and problem
Each kind of data has different needs:
- Business data needs strong consistency.
- Telemetry needs high write volume and TTL.
- Live state needs low-latency reads.

Shared databases couple services and block extraction.

## Decision
- **PostgreSQL** holds transactional business data, with one schema per owning module.
- **MongoDB** holds the telemetry history (a time-series collection with TTL) and diagnostics.
- **Redis** holds ephemeral live state, dedupe, rate limits and lease TTL mirrors, and is never authoritative.
- **One writer per store/namespace.**
- **Exception:** the backend reads the worker's `live:v1:*` keys read-only, through a versioned key contract. The switch criteria (to the backend's own projection) are in [data-architecture.md](../data-architecture.md).

## Alternatives
- **All PostgreSQL** (TimescaleDB for telemetry): simpler ops and a strong option, but it misses the brief's MongoDB learning goal.
- **InfluxDB for telemetry:** purpose-built, but one more technology with no learning goal.
- **The backend building its own live projection now:** cleaner ownership, but duplicate work in the MVP.

## Consequences
- **Pros:** each store fits its workload; ownership is obvious; services can be extracted.
- **Cons:** four stores to run (memory budget); cross-store queries need APIs or events.
- **Risks:** the read-model exception spreads. Rule: every new exception needs its own ADR.

## Acceptance criteria
The ownership table is maintained in data-architecture.md. From Phase 5, each service has its own DB user with grants only on its own schema.

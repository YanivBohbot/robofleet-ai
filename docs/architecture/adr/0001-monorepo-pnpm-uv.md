# ADR-0001: Monorepo with pnpm workspaces and a uv workspace

- **Status:** Accepted (2026-12-06)
- **Date:** 2026-12-06
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 1 (scaffold)

## Context and problem
TypeScript and Python code share event contracts and must change atomically. If they are split across repos, a contract change means coordinated multi-repo releases.

## Decision
One repository:
- `pnpm-workspace.yaml` covers TS packages (`apps/*`, `packages/*`).
- A **uv workspace** covers Python packages (`services/*`, `robotics/python-simulator`, and the Python side of `packages/event-contracts`).
- Python is pinned to **3.12** with `.python-version` and `requires-python`.
- Directories are created only when a phase needs them.

> **Update 2026-12-30 (owner decision): one folder per program, all in `apps/`.** The programs were split between `apps/`, `services/` and `robotics/`, so a reader had to guess where to look. `services/fleet-agent` is now `apps/ai-agent`, `services/telemetry-worker` is `apps/telemetry-worker`, `robotics/python-simulator` is `apps/simulator` and `apps/frontend` is `apps/dashboard`. Only the folders changed: package names, commands, variables, image names and Helm names are the same.

## Alternatives
- **Polyrepo:** clean ownership, but contract drift and release choreography.
- **Nx / Turborepo:** powerful caching, more config. Postpone until builds are slow.
- **Poetry:** mature, but slower, and it doesn't manage Python versions itself.

## Consequences
- **Pros:** an atomic change across contract and consumers in one PR; one CI pipeline; uv is fast and pins the interpreter.
- **Cons:** two toolchains to learn; CI must filter jobs by path.
- **Risks:** tooling sprawl. Mitigated by keeping root scripts thin and adding Turborepo only on evidence.

## Acceptance criteria
On a fresh clone, `pnpm install && pnpm -r test` and `uv sync && uv run pytest` both succeed from the repo root.

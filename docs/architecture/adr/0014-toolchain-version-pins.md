# ADR-0014: Toolchain version pins (TypeScript 6.0, Prisma 7.10)

- **Status:** Accepted (2026-12-06). Approved with the Phase 1 plan and confirmed by the Phase 1 spike.
- **Implementation:** Phase 1 (P1-02 scaffold, P1-07 fleet persistence)
- **Related:** [ADR-0002](0002-nestjs-modular-monolith-first.md), [ADR-0005](0005-json-schema-contracts-and-codegen.md), [ADR-0013](0013-kafka-clients-and-broker.md), [Phase 1 plan](../../roadmap/phase-1-plan.md)

## Problem

Two packages publish their npm `latest` tag on a version the rest of the toolchain can't use, as checked on the registry on 2026-12-06:
- **`typescript`:** `latest` is **7.0.2**, the native Go port. But `ts-jest` 29.4 requires `typescript <7`, `typescript-eslint` 8.74 requires `<6.1`, and `@nestjs/cli` 12 bundles `~6.0.2`.
- **`prisma`:** `latest` is **8.0.0-rc.40**, a release candidate. The last stable release is 7.10.1 (dist-tag `prev`).

So a plain `pnpm add typescript prisma` would install a toolchain that doesn't work together.

## Decision

1. **Pin `typescript` to 6.0.3** across the monorepo, with an exact version in the root `package.json` and the lockfile. Revisit when `ts-jest`, `typescript-eslint` and `@nestjs/cli` support TS 7.
2. **Pin `prisma`, `@prisma/client` and `@prisma/adapter-pg` to exactly 7.10.1.** Revisit Prisma 8 once it is GA and its own upgrade guide has been read.
3. **Prisma 7 settings, verified in the spike:**
   - **Generator:** `provider = "prisma-client"` with an explicit `output`, plus:
     - **`moduleFormat = "cjs"`**: without it, Nest's CommonJS build fails at runtime with `exports is not defined`, a failure Prisma's own NestJS guide documents.
     - **`importFileExtension = "js"`**: without it, the generated code imports `./internal/class.ts`, `tsc` copies that path into `require()` unchanged, and Node fails with `Cannot find module`. We observed this in the spike.
   - **Connection:** `prisma.config.ts` at the app root with `datasource.url = env('DATABASE_URL')`, and the client built with `new PrismaClient({ adapter: new PrismaPg({ connectionString }) })`. The driver adapter is mandatory in v7.
   - **Build scope:** `prisma.config.ts` is excluded from the application build (`tsconfig.build.json` includes only `src`). A compiled `prisma.config.js` next to it takes precedence and breaks `prisma generate`, which we also observed.
   - **Multiple schemas:** `datasource.schemas = ["fleet", "identity"]` with `@@schema(...)` per model works without a preview flag. `prisma migrate dev` emitted `CREATE SCHEMA IF NOT EXISTS` for both.
4. **Pin exact versions for everything else as well**, through the lockfiles (`pnpm-lock.yaml`, `uv.lock`), with `--frozen-lockfile` / `--frozen` in CI. Dependabot proposes the upgrades, which pass CI like any other PR ([ADR-0015](0015-ci-cd-and-delivery-workflow.md)).

## Alternatives

| Alternative | Why not |
|---|---|
| TypeScript 7 with `@swc/jest` instead of `ts-jest` | `typescript-eslint` still caps TS at `<6.1`, so linting would break. Too early in the TS 7 ecosystem |
| Prisma 8 RC | Not GA; a portfolio project shouldn't build on a release candidate |
| The `prisma-client-js` generator | Deprecated in v7 in favour of `prisma-client` |
| An ESM build for NestJS | Possible, but the Nest CLI and most of its ecosystem default to CommonJS. `moduleFormat = "cjs"` is the documented path |

## Consequences

- **Pros:** a toolchain that is reproducible and known to work: TS 6.0.3 strict with Nest decorators and `emitDecoratorMetadata`, Prisma 7.10.1 against PostgreSQL 18.7, all verified in the spike.
- **Cons:** deliberately behind the npm `latest` tags, so upgrades are manual decisions.
- **Risks:** a pin goes stale. Dependabot PRs plus CI catch it, and every upgrade is reviewed by the owner.

## Update 2026-12-07: Python packaging (owner decision)

- **uv 0.13.13** on the dev machine (upgraded from 0.7.19 with `uv self update`, with the owner's approval). CI already installs a current uv through `astral-sh/setup-uv`.
- **`uv_build` (`>=0.13.13,<0.14.0`)** is the build backend of every Python workspace member: `robofleet-event-contracts` (the generated models, with `module-root = "gen/python"`) and `robofleet-simulator`. It is uv's own backend, so it adds no third-party build dependency. The alternatives were `hatchling` (a third-party backend) and no packaging (`pythonpath` settings, which would break in the Dockerfiles).
- The root project stays virtual. It depends on the members (`{ workspace = true }`), so a single `uv sync` installs them editable for tests and mypy.

## Update 2026-12-07: backend build and tests (P1-05)

- **NestJS 12 packages are ESM-only; the backend stays CommonJS.** Node 24 loads them through `require(esm)`, verified by running the built `dist/main.js`. No ESM migration was needed.
- **Jest needs `--experimental-vm-modules`** to do the same inside its module runtime. Jest 30 supports `require(esm)` only when Node's `vm.SourceTextModule` exists, and that class exists only with the flag. We checked this in `jest-runtime`'s source: without the flag, every test that imports `@nestjs/*` fails with `Must use import to load ES Module`. The backend `test` scripts run `node --experimental-vm-modules --disable-warning=ExperimentalWarning node_modules/jest/bin/jest.js`. The tests stay CommonJS, through `ts-jest`.
- **The build is plain `tsc -p tsconfig.build.json`.** `@nestjs/cli` is not installed: for a single app it would only wrap `tsc`, and one dependency fewer means one Dependabot stream fewer. The acceptance criterion below reads "the backend build", not `nest build`.

## Acceptance criteria

`pnpm install --frozen-lockfile` resolves `typescript@6.0.3` and `prisma@7.10.1`. The backend build (`tsc`, see the update above) and `prisma generate` succeed in CI. The backend boots and its Prisma integration test passes against a Testcontainers PostgreSQL 18.

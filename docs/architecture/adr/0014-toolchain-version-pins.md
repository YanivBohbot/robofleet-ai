# ADR-0014: Toolchain version pins (TypeScript 6.0, Prisma 7.10)

- **Status:** Accepted (2026-12-06). Approved with the Phase 1 plan and confirmed by the Phase 1 spike.
- **Implementation:** Phase 1 (P1-02 scaffold; Prisma arrives with user login and roles, P1-06, in the `identity` schema; P1-07 adds `fleet`)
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

## Update 2026-12-07: Prisma in the backend (user login and roles, P1-06)

Prisma first ships with user login and roles (P1-06), so the settings of §3 now run in the repository, not only in the spike:
- **Generated client, not committed.** `prisma/schema.prisma` generates into `src/infrastructure/prisma/generated/` (gitignored, excluded from ESLint and Prettier; the files carry `@ts-nocheck`). `db:generate` runs `prisma generate`; `build`, `typecheck`, `test:int`, root `pnpm verify` and a CI step before `pnpm lint` run it too, because type-aware linting needs the types.
- **`env('DATABASE_URL')` is not used (deviation from §3).** The helper throws while the config file loads, so `prisma generate`, which needs no database, failed in CI, where no `DATABASE_URL` exists. We reproduced this locally (`PrismaConfigEnvError: Cannot resolve environment variable: DATABASE_URL`). `prisma.config.ts` reads `process.env.DATABASE_URL`, as the Prisma 7 config reference recommends for this case, and sets `datasource` only when it is defined. `prisma migrate deploy` without it fails with Prisma's own message ("The datasource.url property is required").
- **`.env` loading.** Prisma 7 no longer reads `.env`. `prisma.config.ts` loads the root `.env` with Node's `process.loadEnvFile`, only when `DATABASE_URL` is not already set, so an explicit value (CI, Testcontainers) always wins. No `dotenv` dependency.
- **Jest** maps `./x.js` imports to `./x` (`moduleNameMapper`), because `importFileExtension = "js"` makes the generated client import `.js` files that exist only as `.ts` until `tsc` runs.
- **Install scripts denied** (`allowBuilds`): `prisma` (preinstall: Node version check only) and `@prisma/engines` (postinstall: downloads the schema engine, which the CLI also downloads on first use; a cold CI runner fetches it during the first `prisma migrate deploy` of the integration test).
- **Migrations** are committed under `prisma/migrations`. The first one was produced offline with `prisma migrate diff --from-empty --to-schema` (the schema engine needs a datasource URL even then; a placeholder was used). The integration test applies them with `migrate deploy` and checks for drift with `migrate diff --from-config-datasource --to-schema --exit-code`.

## Update 2026-12-07: `effect` override for GHSA-7589-6fvf-x4pw (owner decision)

- **Problem:** `@prisma/config` 7.10.1 (a dependency of the `prisma` CLI) pins `effect` to exactly 3.20.0. That version has a high advisory, GHSA-7589-6fvf-x4pw (ReDoS in `Schema.TemplateLiteral`), fixed in `effect` >= 3.22.1. The high advisory fails the CI `security` (`pnpm audit --audit-level high`) and `dependency-review` jobs. No stable Prisma release fixes it yet; the `latest` tag is an 8.0 release candidate (see §2).
- **Exposure:** only the Prisma CLI loads `effect`, to parse our own `prisma.config.ts`. The built backend loads neither `effect` nor `@prisma/config` at runtime (checked through `require.cache` after loading `dist/app.module.js` and the generated client).
- **Decision:** a pnpm override in `pnpm-workspace.yaml`, `'@prisma/config@7.10.1>effect': 3.22.6` (the latest 3.x). It is scoped to that exact `@prisma/config` version, so a Prisma upgrade stops applying it. Rejected: an audit ignore, which keeps the vulnerable version and needs a separate allow-list for `dependency-review`.
- **Verified on the overridden version:** `prisma generate`, the integration suite (`migrate deploy`, the seed run twice, the `migrate diff --exit-code` drift check) and `pnpm verify`.
- **Exit condition:** remove the override when a stable Prisma release pins `effect` >= 3.22.1. **Review date:** 2027-01-15, or at the next Prisma upgrade, whichever comes first.

## Update 2026-12-23: `mysql2` override for GHSA-f763-mv98-7rv9 (owner decision)

- **Problem:** `prisma` 7.10.1 pins `mysql2` to exactly 3.24.4. That version has a high advisory, GHSA-f763-mv98-7rv9 (SQL injection under the server's `NO_BACKSLASH_ESCAPES` SQL mode), fixed in `mysql2` >= 3.25.0. The advisory fails the CI `pnpm audit --audit-level high` job on every pull request.
- **Exposure:** only the Prisma CLI's MySQL support loads `mysql2`. We use PostgreSQL, so it never runs here.
- **Decision:** a pnpm override in `pnpm-workspace.yaml`, `'prisma@7.10.1>mysql2': 3.27.0` (the latest 3.x, same major version). It is scoped to that exact `prisma` version, so a Prisma upgrade stops applying it. Rejected: upgrading to Prisma 8.0.1 (which pins `mysql2` 3.26.1), a major upgrade out of proportion to an audit fix.
- **Verified on the overridden version:** `pnpm audit --audit-level high` (no high advisory left), `prisma generate`, `prisma validate`, `pnpm typecheck`, the backend unit tests and the backend integration suite (`test:int`).
- **Exit condition:** remove the override when the project moves to a Prisma release that pins `mysql2` >= 3.25.0. **Review date:** 2027-01-15, or at the next Prisma upgrade, whichever comes first.

## Update 2026-12-31: `ws` override and `js-yaml` update (owner decision)

- **Problem:** six high advisories, all denial of service, fail the CI `pnpm audit --audit-level high` job on every pull request. `ws` 8.23.0: GHSA-rx28-c24h-x234, GHSA-w7p6-25gg-jppr, GHSA-8862-65x6-997w and GHSA-25qv-j4h4-x525, all fixed in 8.23.4. `js-yaml` 3.15.2 and 4.3.2: GHSA-2xrw-5p2q-h55j, fixed in 3.15.3 and 4.3.3.
- **Exposure:** `ws` runs in the backend, where it serves the robot channel (ADR-0026). The backend listens on 127.0.0.1, and a robot connection needs a service account's token, checked before the upgrade. `js-yaml` is used by the test tools, the contract generator and the assistant's MongoDB notes server.
- **Decision:** `ws` 8.23.4 in `apps/backend`, and a pnpm override in `pnpm-workspace.yaml`, `'@nestjs/platform-ws@12.7.3>ws': 8.23.4`, because `@nestjs/platform-ws` 12.7.3 pins `ws` to exactly 8.23.0. It is scoped to that exact version. `js-yaml` only needed a lockfile update. Rejected for now: NestJS 12.8.0 (which pins `ws` 8.23.4), because it moves every NestJS package at once.
- **Verified on the new versions:** `pnpm audit --audit-level high` (no high advisory left), the contract generator (same output), the backend integration suite (`test:int`), the fleet agent's MongoDB integration tests and `pnpm verify`.
- **Exit condition:** remove the override when the project moves to NestJS 12.8.0 or later. **Review date:** 2027-01-15, or at the next NestJS upgrade, whichever comes first.

## Acceptance criteria

`pnpm install --frozen-lockfile` resolves `typescript@6.0.3` and `prisma@7.10.1`. The backend build (`tsc`, see the update above) and `prisma generate` succeed in CI. The backend boots and its Prisma integration test passes against a Testcontainers PostgreSQL 18.

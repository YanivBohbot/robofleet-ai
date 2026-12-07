# @robofleet/backend

> **Status:** Skeleton **implemented** (P1-05, 2026-12-07). User login and roles **implemented** (P1-06, 2026-12-07). Fleet (P1-07) and Live-state (P1-11) are next.

NestJS 12 modular monolith ([ADR-0002](../../docs/architecture/adr/0002-nestjs-modular-monolith-first.md)). It compiles to CommonJS with plain `tsc` ([ADR-0014](../../docs/architecture/adr/0014-toolchain-version-pins.md)).

## Run

```bash
pnpm infra:up                                   # PostgreSQL + Redis (and Kafka) on 127.0.0.1
pnpm --filter @robofleet/backend db:migrate     # apply prisma/migrations (identity schema)
pnpm --filter @robofleet/backend db:seed        # one dev user per role, SEED_*_PASSWORD from .env
pnpm --filter @robofleet/backend build          # runs prisma generate, then tsc
pnpm --filter @robofleet/backend start          # reads the root .env (see .env.example)
curl -i http://127.0.0.1:3000/health/ready
curl -i -X POST http://127.0.0.1:3000/api/v1/auth/login   -H 'content-type: application/json'   -d '{"email":"admin@robofleet.local","password":"<SEED_ADMIN_PASSWORD>"}'
```

The root `.env` needs the backend variables of `.env.example`: `DATABASE_URL`, `REDIS_URL`, `JWT_SECRET` and the five `SEED_*_PASSWORD`. Prisma 7 does not read `.env` by itself; `prisma.config.ts` loads the root one when `DATABASE_URL` is not already set.

## Layout and boundaries

| Path | Layer | May import |
|---|---|---|
| `src/main.ts`, `app.module.ts`, `bootstrap.ts` | `app` (composition root) | everything |
| `src/config/` | `config`: environment validation | `config` |
| `src/common/` | `common`: correlation id, logging, problem details | `common`, `config` |
| `src/infrastructure/<name>/` | `infrastructure`: PostgreSQL pool, Redis client, Prisma Client | `config`, `common` |
| `src/modules/<name>/` | `module`: features (health, auth) | `config`, `common`, `infrastructure`, **its own files only** |

`eslint-plugin-boundaries` enforces this table (root `eslint.config.mjs`). `src/seed.ts` is a second composition root (the `db:seed` entry point).

Inside a module: `domain/` (plain TypeScript) → `application/` (use cases and ports) → `adapters/` (Prisma, argon2, JWT, HTTP). The route decorators `@Public()`, `@Roles()` and `ALL_ROLES` live in `src/common/auth/`, because every module declares them and no module may import `auth`.

**Prisma** (ADR-0014): `prisma/schema.prisma`, one PostgreSQL schema per owning module (`identity` today, owned by `auth`), committed migrations in `prisma/migrations`. The client is generated into `src/infrastructure/prisma/generated/` (gitignored) by `db:generate`, which `build`, `typecheck`, `test:int`, the root `pnpm verify` and CI run first.

## Behaviour

- **Configuration:** validated before Nest starts (`src/config/env.validation.ts`). An invalid environment ends in one JSON line on stderr and exit code 1. The line names the variables, never their values.
- **Logs:** JSON lines (pino). Each HTTP request gets a correlation id: `x-correlation-id` when the caller sends a valid one (`[A-Za-z0-9._-]{1,64}`), otherwise a new UUID. The id is echoed in the response and written as `correlation_id` on every line logged during that request. `Authorization` and cookies are redacted. Health probes are not logged.
- **Errors:** every error is `application/problem+json` (RFC 9457), with `correlation_id`. A 4xx explains the request problem. A 5xx carries no message or stack; the error is logged server-side.
- **Health** (no auth, root path):
  - `/health/live` checks only that the process serves HTTP.
  - `/health/ready` pings PostgreSQL (`SELECT 1`) and Redis (`PING`), each with a 1 s timeout. It answers 503 problem details with per-dependency `checks` when one is down, and hides the driver error.
  - The app boots even if PostgreSQL or Redis is down.
- **Validation:** one global `ValidationPipe` (class-validator, whitelist). An unknown field is a 400, not silently dropped.
- **Auth** (`src/modules/auth`, ADR-0011):
  - `POST /api/v1/auth/login` returns `{ access_token, token_type: "Bearer", expires_in_s: 900, role }`. The token is HS256, signed with `JWT_SECRET`, and carries `sub`, `role`, `iss` and `aud`. Passwords are argon2id (19 MiB, t=2, p=1). Unknown email and wrong password get the same 401.
  - Limited to 5 requests per minute per client IP; the 6th gets 429 problem details.
  - Two global guards run on every route: a valid Bearer token (else 401), then the route's `@Roles(...)` (else 403). A route without `@Roles` is denied to everyone (fail closed). `@Public()` (health, login) skips both.
  - Startup refuses the `.env.example` `JWT_SECRET` unless `NODE_ENV=development`.
- **Business routes** live under `/api/v1` (login only; fleet arrives in P1-07).

## Tests

| Command | Needs |
|---|---|
| `pnpm --filter @robofleet/backend test`: unit + in-process e2e with fake dependencies | nothing |
| `pnpm --filter @robofleet/backend test:int`: builds, migrates and seeds a PostgreSQL container, then runs `dist/main.js` against it and Redis (login with a seeded user, schema drift check) | Docker |

Details: [testing strategy](../../docs/testing/testing-strategy.md).

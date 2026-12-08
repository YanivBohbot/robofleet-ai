# @robofleet/backend

> **Status:** Skeleton **implemented** (P1-05, 2026-12-07). User login and roles **implemented** (P1-06, 2026-12-07). Robot registry **implemented** (P1-07, 2026-12-07). Live-state (P1-11) is next.

NestJS 12 modular monolith ([ADR-0002](../../docs/architecture/adr/0002-nestjs-modular-monolith-first.md)). It compiles to CommonJS with plain `tsc` ([ADR-0014](../../docs/architecture/adr/0014-toolchain-version-pins.md)).

## Run

```bash
pnpm infra:up                                   # PostgreSQL + Redis (and Kafka) on 127.0.0.1
pnpm --filter @robofleet/backend db:migrate     # apply prisma/migrations (identity and fleet schemas)
pnpm --filter @robofleet/backend db:seed        # one dev user per role + the simulator service account, SEED_*_PASSWORD from .env
pnpm --filter @robofleet/backend build          # runs prisma generate, then tsc
pnpm --filter @robofleet/backend start          # reads the root .env (see .env.example)
curl -i http://127.0.0.1:3000/health/ready
curl -i -X POST http://127.0.0.1:3000/api/v1/auth/login   -H 'content-type: application/json'   -d '{"email":"admin@robofleet.local","password":"<SEED_ADMIN_PASSWORD>"}'
curl -i -X POST http://127.0.0.1:3000/api/v1/robots   -H "authorization: Bearer $TOKEN" -H 'content-type: application/json'   -d '{"serial_number":"SIM-AMR-0001","model":"sim-amr-v1","site_id":"warehouse-1","capabilities":["navigate"]}'
curl -i 'http://127.0.0.1:3000/api/v1/robots?limit=2' -H "authorization: Bearer $TOKEN"
```

The root `.env` needs the backend variables of `.env.example`: `DATABASE_URL`, `REDIS_URL`, `JWT_SECRET` and the six `SEED_*_PASSWORD` (one per role, plus `SEED_SIMULATOR_PASSWORD` for the simulator's service account). Prisma 7 does not read `.env` by itself; `prisma.config.ts` loads the root one when `DATABASE_URL` is not already set.

## Layout and boundaries

| Path | Layer | May import |
|---|---|---|
| `src/main.ts`, `app.module.ts`, `bootstrap.ts` | `app` (composition root) | everything |
| `src/config/` | `config`: environment validation | `config` |
| `src/common/` | `common`: correlation id, logging, problem details | `common`, `config` |
| `src/infrastructure/<name>/` | `infrastructure`: PostgreSQL pool, Redis client, Prisma Client | `config`, `common` |
| `src/modules/<name>/` | `module`: features (health, auth, fleet) | `config`, `common`, `infrastructure`, **its own files only** |

`eslint-plugin-boundaries` enforces this table (root `eslint.config.mjs`). A second rule there keeps each module on its own Prisma models: `prisma.user` is an error in `fleet`, `prisma.robot` in `auth`. `src/seed.ts` is a second composition root (the `db:seed` entry point).

Inside a module: `domain/` (plain TypeScript) → `application/` (use cases and ports) → `adapters/` (Prisma, argon2, JWT, HTTP). The route decorators `@Public()`, `@Roles()` and `ALL_ROLES` live in `src/common/auth/`, because every module declares them and no module may import `auth`.

**Prisma** (ADR-0014): `prisma/schema.prisma`, one PostgreSQL schema per owning module (`identity` owned by `auth`, `fleet` owned by `fleet`), committed migrations in `prisma/migrations`. The client is generated into `src/infrastructure/prisma/generated/` (gitignored) by `db:generate`, which `build`, `typecheck`, `test:int`, the root `pnpm verify` and CI run first.

## Behaviour

- **Configuration:** validated before Nest starts (`src/config/env.validation.ts`). An invalid environment ends in one JSON line on stderr and exit code 1. The line names the variables, never their values.
- **Logs:** JSON lines (pino). Each HTTP request gets a correlation id: `x-correlation-id` when the caller sends a valid one (`[A-Za-z0-9._-]{1,64}`), otherwise a new UUID. The id is echoed in the response and written as `correlation_id` on every line logged during that request. `Authorization` and cookies are redacted. Health probes are not logged.
- **Errors:** every error is `application/problem+json` (RFC 9457), with `correlation_id`. A 4xx explains the request problem. A 5xx carries no message or stack; the error is logged server-side.
- **Health** (no auth, root path):
  - `/health/live` checks only that the process serves HTTP.
  - `/health/ready` pings PostgreSQL (`SELECT 1`) and Redis (`PING`), each with a 1 s timeout. It answers 503 problem details with per-dependency `checks` when one is down, and hides the driver error.
  - The app boots even if PostgreSQL or Redis is down.
- **Validation:** one global `ValidationPipe` (class-validator, whitelist). An unknown field is a 400, not silently dropped. A 400 lists `errors: [{ field, message }]` (openapi `Problem`, nested fields dotted), never the rejected values. An unknown field gets the fixed message "This field is not allowed.", and a key that is not plain `[A-Za-z0-9_.-]{1,64}` is reported as `(unknown field)`: caller-chosen keys are not echoed. No implicit conversion: a numeric query parameter needs `@Type(() => Number)`.
- **Auth** (`src/modules/auth`, ADR-0011):
  - `POST /api/v1/auth/login` returns `{ access_token, token_type: "Bearer", expires_in_s: 900, role }`. The token is HS256, signed with `JWT_SECRET`, and carries `sub`, `role`, `iss` and `aud`. Passwords are argon2id (19 MiB, t=2, p=1). Unknown email and wrong password get the same 401.
  - Limited to 5 requests per minute per client IP; the 6th gets 429 problem details.
  - Two global guards run on every route: a valid Bearer token (else 401), then the route's `@Roles(...)` (else 403). A route without `@Roles` is denied to everyone (fail closed). `@Public()` (health, login) skips both.
  - Startup refuses the `.env.example` `JWT_SECRET` unless `NODE_ENV=development`.
- **Robot registry** (`src/modules/fleet`, owns the `fleet` schema):
  - `POST /api/v1/robots` (ADMIN): `robot_id` = `rbt-` + lowercase `serial_number`. A new robot gives 201 with `Location`. An identical re-registration gives 200 with the stored robot (same `registered_at`). Any difference gives 409 problem details listing the differing fields, including a serial that differs only by case. Capabilities are compared as a set. A concurrent duplicate insert (unique violation) is re-read and compared, so it is never a 500. Text fields are ASCII-only patterns (`model`, `site_id`: `[A-Za-z0-9._:-]{1,64}`; versions: `[A-Za-z0-9.+_-]{1,32}`), so NUL and control characters are a 400 before they reach PostgreSQL. At most 6 capabilities, and uniqueness is checked in linear time.
  - `GET /api/v1/robots` (any role): filters `site_id`, `model`; `limit` 1 to 200 (default 50); keyset pagination on `robot_id` with an opaque `cursor` (base64url). `next_cursor` is `null` on the last page; a malformed cursor is a 400.
  - `GET /api/v1/robots/{robot_id}` (any role): 404 when unknown, 400 when the id does not match `^rbt-[a-z0-9-]{1,40}$`.
  - **Route order:** Express 5 has no inline regex params, so `GET /robots/:robot_id` also matches `/robots/live`. The live-state story (P1-11) must register `GET /robots/live` before `/:robot_id`. Nest mounts routes in module scan order, so import its module before `FleetModule` in `AppModule`, and keep an e2e test that `GET /robots/live` does not answer the robot_id 400.
- **Business routes** live under `/api/v1` (login, robots).

## Tests

| Command | Needs |
|---|---|
| `pnpm --filter @robofleet/backend test`: unit + in-process e2e with fake dependencies | nothing |
| `pnpm --filter @robofleet/backend test:int`: builds, migrates and seeds a PostgreSQL container, then runs `dist/main.js` against it and Redis (login with seeded users, schema drift check, robot registry over HTTP including concurrent registration, the Prisma robot repository) | Docker |

Details: [testing strategy](../../docs/testing/testing-strategy.md).

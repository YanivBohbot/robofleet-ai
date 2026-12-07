# @robofleet/backend

> **Status:** Skeleton **implemented** (P1-05, 2026-12-07). Auth (P1-06), Fleet (P1-07) and Live-state (P1-11) are next.

NestJS 12 modular monolith ([ADR-0002](../../docs/architecture/adr/0002-nestjs-modular-monolith-first.md)). It compiles to CommonJS with plain `tsc` ([ADR-0014](../../docs/architecture/adr/0014-toolchain-version-pins.md)).

## Run

```bash
pnpm infra:up                                   # PostgreSQL + Redis (and Kafka) on 127.0.0.1
pnpm --filter @robofleet/backend build
pnpm --filter @robofleet/backend start          # reads the root .env (see .env.example)
curl -i http://127.0.0.1:3000/health/ready
```

## Layout and boundaries

| Path | Layer | May import |
|---|---|---|
| `src/main.ts`, `app.module.ts`, `bootstrap.ts` | `app` (composition root) | everything |
| `src/config/` | `config`: environment validation | `config` |
| `src/common/` | `common`: correlation id, logging, problem details | `common`, `config` |
| `src/infrastructure/<name>/` | `infrastructure`: PostgreSQL pool, Redis client | `config`, `common` |
| `src/modules/<name>/` | `module`: features (health today) | `config`, `common`, `infrastructure`, **its own files only** |

`eslint-plugin-boundaries` enforces this table (root `eslint.config.mjs`).

## Behaviour

- **Configuration:** validated before Nest starts (`src/config/env.validation.ts`). An invalid environment ends in one JSON line on stderr and exit code 1. The line names the variables, never their values.
- **Logs:** JSON lines (pino). Each HTTP request gets a correlation id: `x-correlation-id` when the caller sends a valid one (`[A-Za-z0-9._-]{1,64}`), otherwise a new UUID. The id is echoed in the response and written as `correlation_id` on every line logged during that request. `Authorization` and cookies are redacted. Health probes are not logged.
- **Errors:** every error is `application/problem+json` (RFC 9457), with `correlation_id`. A 4xx explains the request problem. A 5xx carries no message or stack; the error is logged server-side.
- **Health** (no auth, root path):
  - `/health/live` checks only that the process serves HTTP.
  - `/health/ready` pings PostgreSQL (`SELECT 1`) and Redis (`PING`), each with a 1 s timeout. It answers 503 problem details with per-dependency `checks` when one is down, and hides the driver error.
  - The app boots even if PostgreSQL or Redis is down.
- **Business routes** live under `/api/v1` (none yet).

## Tests

| Command | Needs |
|---|---|
| `pnpm --filter @robofleet/backend test`: unit + in-process e2e with fake dependencies | nothing |
| `pnpm --filter @robofleet/backend test:int`: builds, then runs `dist/main.js` against real containers | Docker |

Details: [testing strategy](../../docs/testing/testing-strategy.md).

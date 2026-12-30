# @robofleet/backend

> **Status:** Skeleton **implemented** (P1-05, 2026-12-07). User login and roles **implemented** (P1-06, 2026-12-07). Robot registry **implemented** (P1-07, 2026-12-07). Live robot state API **implemented** (P1-11, 2026-12-09, in review). `GET /api/v1/auth/me` **implemented** (2026-12-15, for ADR-0020, in review). Robot command channel and emergency stop **implemented** (2026-12-27, [ADR-0026](../../docs/architecture/adr/0026-robot-command-channel.md)); missions **implemented** (2026-12-28, same ADR). Manual driving **implemented** (2026-12-28, [ADR-0027](../../docs/architecture/adr/0027-manual-driving.md)); the dashboard's Operations view calls it.

NestJS 12 modular monolith ([ADR-0002](../../docs/architecture/adr/0002-nestjs-modular-monolith-first.md)). It compiles to CommonJS with plain `tsc` ([ADR-0014](../../docs/architecture/adr/0014-toolchain-version-pins.md)).

## Run

```bash
pnpm infra:up                                   # PostgreSQL + Redis (and Kafka) on 127.0.0.1
pnpm --filter @robofleet/backend db:migrate     # apply prisma/migrations (identity, fleet, control and mission schemas)
pnpm --filter @robofleet/backend db:seed        # one dev user per role + the simulator service account, SEED_*_PASSWORD from .env
pnpm --filter @robofleet/backend build          # runs prisma generate, then tsc
pnpm --filter @robofleet/backend start          # reads the root .env (see .env.example)
curl -i http://127.0.0.1:3000/health/ready
curl -i -X POST http://127.0.0.1:3000/api/v1/auth/login   -H 'content-type: application/json'   -d '{"email":"admin@robofleet.local","password":"<SEED_ADMIN_PASSWORD>"}'
curl -i http://127.0.0.1:3000/api/v1/auth/me -H "authorization: Bearer $TOKEN"
curl -i -X POST http://127.0.0.1:3000/api/v1/robots   -H "authorization: Bearer $TOKEN" -H 'content-type: application/json'   -d '{"serial_number":"SIM-AMR-0001","model":"sim-amr-v1","site_id":"warehouse-1","capabilities":["navigate"]}'
curl -i 'http://127.0.0.1:3000/api/v1/robots?limit=2' -H "authorization: Bearer $TOKEN"
curl -i 'http://127.0.0.1:3000/api/v1/robots/live?site_id=warehouse-1' -H "authorization: Bearer $TOKEN"
curl -i http://127.0.0.1:3000/api/v1/robots/rbt-sim-amr-0001/live -H "authorization: Bearer $TOKEN"
curl -i -X POST http://127.0.0.1:3000/api/v1/robots/rbt-sim-amr-0001/emergency-stop -H "authorization: Bearer $TOKEN"
curl -i -X POST http://127.0.0.1:3000/api/v1/robots/rbt-sim-amr-0001/manual-control -H "authorization: Bearer $TOKEN"
```

The root `.env` needs the backend variables of `.env.example`: `DATABASE_URL`, `REDIS_URL`, `JWT_SECRET` and the six `SEED_*_PASSWORD` (one per human role, plus `SEED_SIMULATOR_PASSWORD` for the simulator's service account). Prisma 7 does not read `.env` by itself; `prisma.config.ts` loads the root one when `DATABASE_URL` is not already set.


### Container images (Kubernetes step K1, ADR-0021)

[`Dockerfile`](Dockerfile) has two targets, built from the repository root (the pnpm workspace):

```bash
docker build -f apps/backend/Dockerfile --target runtime -t robofleet/backend:dev .          # node dist/main.js
docker build -f apps/backend/Dockerfile --target migrate -t robofleet/backend-migrate:dev .  # prisma migrate deploy, then the seed
```

Both run as uid 10001 with `NODE_ENV=production`, so the published example `JWT_SECRET` is refused. Configuration comes from the environment only (the same variables as above; set `BACKEND_HOST=0.0.0.0` in a container). The migrate image ships the Prisma CLI and its schema engine (fetched at build time, never at run time); it needs `DATABASE_URL` and the six `SEED_*_PASSWORD`.

`node scripts/dev-secrets.mjs` (from the repository root) replaces the published `JWT_SECRET`, `SEED_*_PASSWORD` and `SIM_API_PASSWORD` in `.env` with random values. Run `db:seed` and restart the backend after it.

## Layout and boundaries

| Path | Layer | May import |
|---|---|---|
| `src/main.ts`, `app.module.ts`, `bootstrap.ts`, `src/wiring/` | `app` (composition root) | everything |
| `src/config/` | `config`: environment validation | `config` |
| `src/common/` | `common`: correlation id, logging, problem details | `common`, `config` |
| `src/infrastructure/<name>/` | `infrastructure`: PostgreSQL pool, Redis client, Prisma Client | `config`, `common` |
| `src/modules/<name>/` | `module`: features (health, auth, fleet, live-state, control, mission) | `config`, `common`, `infrastructure`, **its own files only** |

`eslint-plugin-boundaries` enforces this table (root `eslint.config.mjs`). When one module needs another, it declares a port and the composition root implements it: `src/wiring/fleet-registered-robots.ts` adapts the fleet module's exported `RobotRegistryService` to the live-state module's `RegisteredRobots` port, and `AppModule` passes it to `LiveStateModule.forRoot(...)`. Only robot ids and booleans cross over; live-state never imports fleet. A second rule there keeps each module on its own Prisma models: `prisma.user` is an error in `fleet`, `prisma.robot` in `auth`. `src/seed.ts` is a second composition root (the `db:seed` entry point).

Inside a module: `domain/` (plain TypeScript) → `application/` (use cases and ports) → `adapters/` (Prisma, argon2, JWT, HTTP). The route decorators `@Public()`, `@Roles()` and `ALL_ROLES` live in `src/common/auth/`, because every module declares them and no module may import `auth`.

**Prisma** (ADR-0014): `prisma/schema.prisma`, one PostgreSQL schema per owning module (`identity` owned by `auth`, `fleet` by `fleet`, `control` by `control`, `mission` by `mission`), committed migrations in `prisma/migrations`. The client is generated into `src/infrastructure/prisma/generated/` (gitignored) by `db:generate`, which `build`, `typecheck`, `test:int`, the root `pnpm verify` and CI run first.

## Behaviour

- **Configuration:** validated before Nest starts (`src/config/env.validation.ts`). An invalid environment ends in one JSON line on stderr and exit code 1. The line names the variables, never their values.
- **Logs:** JSON lines (pino). Each HTTP request gets a correlation id: `x-correlation-id` when the caller sends a valid one (`[A-Za-z0-9._-]{1,64}`), otherwise a new UUID. The id is echoed in the response and written as `correlation_id` on every line logged during that request. `Authorization` and cookies are redacted. Health probes (unless refused with a 403) and successful motion orders are not logged.
- **Requests from another site** (`src/common/http/request-source.ts`, ADR-0011): refused with 403 before the guards and the login limit, on every route and at the WebSocket upgrade. `Host` must be an IP address, `localhost` or a name of `BACKEND_ALLOWED_HOSTS` (comma-separated, empty by default). `Sec-Fetch-Site`, when present, must be `same-origin` or `none`. `Origin`, when present, must be the same host or this machine. There is no CORS.
- **Errors:** every error is `application/problem+json` (RFC 9457), with `correlation_id`. A 4xx explains the request problem. A 5xx carries no message or stack; the error is logged server-side.
- **Health** (no auth, root path):
  - `/health/live` checks only that the process serves HTTP.
  - `/health/ready` pings PostgreSQL (`SELECT 1`) and Redis (`PING`), each with a 1 s timeout. It answers 503 problem details with per-dependency `checks` when one is down, and hides the driver error.
  - The app boots even if PostgreSQL or Redis is down.
- **Validation:** one global `ValidationPipe` (class-validator, whitelist). An unknown field is a 400, not silently dropped. A 400 lists `errors: [{ field, message }]` (openapi `Problem`, nested fields dotted), never the rejected values. An unknown field gets the fixed message "This field is not allowed.", and a key that is not plain `[A-Za-z0-9_.-]{1,64}` is reported as `(unknown field)`: caller-chosen keys are not echoed. No implicit conversion: a numeric query parameter needs `@Type(() => Number)`.
- **Auth** (`src/modules/auth`, ADR-0011):
  - `POST /api/v1/auth/login` returns `{ access_token, token_type: "Bearer", expires_in_s: 900, role }`. The token is HS256, signed with `JWT_SECRET`, and carries `sub`, `role`, `iss` and `aud`. Passwords are argon2id (19 MiB, t=2, p=1). Unknown email and wrong password get the same 401.
  - `GET /api/v1/auth/me` (any human role) returns exactly `{ sub, role }`: the caller's user id and the role **stored now** in `identity.users`, not the token's claim, so a role change shows at once. The fleet agent's maintenance approval asks here before resuming (ADR-0020). A valid token whose user no longer exists, or whose `sub` is not a UUID, gets the same 401 as an invalid token (`WWW-Authenticate: Bearer`). `Cache-Control: no-store`. Not rate-limited, like every authenticated route. The `User` model has no "disabled" flag yet: deleting the user is the only way to revoke it here.
  - Limited to 5 requests per minute per client IP; the 6th gets 429 problem details.
  - Two global guards run on every route: a valid Bearer token (else 401), then the route's `@Roles(...)` (else 403). A route without `@Roles` is denied to everyone (fail closed). `@Public()` (health, login) skips both.
  - Startup refuses the `.env.example` `JWT_SECRET` unless `NODE_ENV=development`.
  - Six roles: five human ones (`ALL_ROLES`), and `SIMULATOR` for the simulator's service account, which may only call `POST /api/v1/robots` and open the robot channel.
- **Robot registry** (`src/modules/fleet`, owns the `fleet` schema):
  - `POST /api/v1/robots` (ADMIN, SIMULATOR): `robot_id` = `rbt-` + lowercase `serial_number`. A new robot gives 201 with `Location`. An identical re-registration gives 200 with the stored robot (same `registered_at`). Any difference gives 409 problem details listing the differing fields, including a serial that differs only by case. Capabilities are compared as a set. A concurrent duplicate insert (unique violation) is re-read and compared, so it is never a 500. Text fields are ASCII-only patterns (`model`, `site_id`: `[A-Za-z0-9._:-]{1,64}`; versions: `[A-Za-z0-9.+_-]{1,32}`), so NUL and control characters are a 400 before they reach PostgreSQL. At most 6 capabilities, and uniqueness is checked in linear time.
  - `GET /api/v1/robots` (any human role): filters `site_id`, `model`; `limit` 1 to 200 (default 50); keyset pagination on `robot_id` with an opaque `cursor` (base64url). `next_cursor` is `null` on the last page; a malformed cursor is a 400.
  - `GET /api/v1/robots/{robot_id}` (any human role): 404 when unknown, 400 when the id does not match `^rbt-[a-z0-9-]{1,40}$`.
  - **Route order:** Express 5 has no inline regex params, so `GET /robots/:robot_id` also matches `/robots/live`. `AppModule` imports `LiveStateModule` before `FleetModule` (Nest mounts routes in module scan order). `test/live-state.e2e-spec.ts` checks that `GET /robots/live` is the live route; swapping the two imports makes 7 of its tests fail (checked once by mutation).
- **Live robot state** (`src/modules/live-state`, P1-11, owns no store):
  - Reads the Redis read model `live:v1:robot:{robot_id}` **read-only** (ADR-0007 exception A2: the telemetry worker is the single writer). The Testcontainers test checks with `INFO commandstats` that serving both routes sends only `HGETALL` (no write, no MULTI/EXEC).
  - `GET /api/v1/robots/live` (any human role): optional `site_id` filter (`SiteId` pattern, else 400; any other query parameter is a 400). Returns `{ items, generated_at }`. The fleet registry decides which robots exist: every registered robot matching the filter, ordered by robot_id; a hash of an unregistered robot is never returned. All the hashes are read in one round trip (node-redis automatic pipelining: every `HGETALL` is issued in the same tick, and the client flushes them in one write). Not paginated: at most 2,000 robots per snapshot (the PRD's largest load test is 1,000); more is a 500 with an error log, never a truncated list.
  - `GET /api/v1/robots/{robot_id}/live` (any human role): 400 when the id does not match `^rbt-[a-z0-9-]{1,40}$`, 404 when the robot is not registered (even if a hash exists), else the robot's state.
  - Every hash is validated against the `live.v1` contract (`domain/live-hash.ts`). A robot without a hash, with an invalid hash, or whose key is not a hash (WRONGTYPE) is returned as `connectivity: UNKNOWN` with every other property null. An invalid hash logs a warning with the robot_id and the failed rules (`x_m: pattern`), never the values. One bad hash never fails the list.
  - Mapping: decimal strings become numbers (a non-finite one such as `1e400` makes the hash invalid), `"true"`/`"false"` booleans, absent fields `null`. `pose` (`frame_id: map`) only when `x_m`, `y_m` and `yaw_rad` are all present. `last_seen_at` is passed through; `generated_at` is the server clock.
  - Redis unreachable, timed out (1 s per read) or answering an error other than WRONGTYPE: 503 problem details with no cause; the error class and message are logged server-side with the correlation id.
  - **Connectivity:** the telemetry worker stores `ONLINE`, `STALE` (3 s of silence) and `OFFLINE` (10 s), and the backend returns what is stored, with one exception. A robot stored as `ONLINE` whose `updated_at` is more than 10 s old is returned as `STALE`: the worker has stopped, so nobody updates the state (ADR-0022). A mission for that robot is then refused. Emergency stop, reset and manual driving do not read the live state. A robot that is `STALE` or `OFFLINE` keeps its last values.
  - **Validator:** the backend does not depend on Ajv, so `live-hash.ts` is a hand-written validator of the schema's small keyword set. `live-hash.contract.spec.ts` checks it against `packages/event-contracts` (same fields, order, required list, patterns, enums and keywords; every golden fixture gets the Ajv/Pydantic verdict), so a schema change fails CI until the validator follows.
- **Robot command channel** (`src/modules/control`, ADR-0026, owns the `control` schema):
  - The simulator opens a WebSocket on `/api/v1/robot-channel`. `RobotChannelAdapter` checks its token before the upgrade: only the account `ROBOT_CHANNEL_EMAIL` passes (401 or 403 otherwise). The gateway declares no `@SubscribeMessage` handler, so the global guards do not run on robot messages; `JwtAuthGuard` refuses any such handler added later.
  - `domain/robot-message.ts` validates every message by hand, like `live-hash.ts`, and `robot-message.contract.spec.ts` ties it to the schemas and fixtures. An invalid message, or one above 512 KB, closes the connection.
  - When the listener (or the robot registry) fails, the same message is tried again every 5 s and the next ones wait behind it, up to 2000. The connection stays open, and commands and their answers are never delayed. Closing the connection drops the waiting messages: the next `hello` repairs the state.
  - A robot belongs to the connection whose `hello` listed it last. A `hello` may be repeated: it adds or refreshes robots and removes none. Unregistered robots are ignored with a warning. The holders are kept in memory, so this works with **one** backend process.
  - `POST /api/v1/robots/{robot_id}/emergency-stop` and `.../emergency-stop/reset` (ADMIN, FLEET_OPERATOR): 200 only when the robot confirmed; 409 with the robot's reason, or when a newer emergency stop overtook the command; 503 not connected (nothing sent); 504 no confirmation within 2 s, the robot may still be moving. Never retried.
  - **Without the database**, an emergency stop still reaches a robot that is already connected, and the missing audit row is logged as an error. Every other command answers 503 and is not sent. A robot cannot open a new connection until the database is back.
  - **A stop beats older commands.** It does not wait for the database, so it can overtake a reset or a mission that does. The older command is then not sent (`SUPERSEDED`).
  - Every command is a row of `control.commands`. `PENDING` means that the outcome is unknown: the backend stopped, or the database was too slow, at that moment.
- **Manual driving** (`ManualDrivingService` in `src/modules/control`, ADR-0027). ADMIN and FLEET_OPERATOR only:
  - `POST /api/v1/robots/{robot_id}/manual-control` takes control: 201 with a `session_id` once the robot confirmed. `.../{session_id}/drive` sends one motion order `{ sequence, linear_mps, angular_radps }` and returns the last state the robot sent (all null before the first one). `.../{session_id}/release` gives the robot back.
  - **One driver per robot, in memory.** The robot is reserved before the first `await`, so only one of two simultaneous requests succeeds. An ADMIN may take over from a FLEET_OPERATOR, and anyone may replace their own session. The old session stays active until the robot has accepted the new one. A restart of the backend loses the sessions: the robots stop by themselves.
  - **The backend never invents, repeats or renumbers an order.** One whose `sequence` does not increase is not forwarded, and gets a 200. No order is stored, and a successful one writes no request line in the logs.
  - **A session needs orders and reports.** It ends after 5 s without a forwarded order, or 5 s without a `driving_state` of the robot (a restarted simulator does not say that it lost the session). This is checked at each access, without timers. An emergency stop ends it at once.
  - 409 says who or what prevents it, and why a session ended. 503: nothing was sent. 504: the robot did not confirm. 429: more than 30 orders in one second for a session, or more than 10 takes and releases in 10 seconds for a user (the emergency stop is never limited).
  - **After an unconfirmed start, nothing more is sent.** If the robot did start, it stands still, may refuse missions for 5 s, then ends that session and waits. A new request replaces it. An automatic `END_MANUAL` would send it on patrol with nobody in control. After an unconfirmed **release**, the robot may be moving on its own again.
  - A release can be repeated, and always asks the robot. No order is forwarded after it, even when it fails.
  - `driving_state` messages are handled at once, like command answers: behind a slow database they would fill the queue and close the channel.
- **Missions** (`src/modules/mission`, ADR-0026, owns the `mission` schema):
  - `POST /api/v1/missions` (ADMIN, FLEET_OPERATOR) checks the robot (in service, `navigate`, online, battery 25 % or more, not stopped, not charging), stores the mission as `ASSIGNED`, then sends the start. `IN_PROGRESS` when the robot accepted, still `ASSIGNED` when it did not confirm. A refusal is a 409 and the mission stays in the history as `FAILED`. The limits of the warehouse are the robot's decision.
  - `POST /api/v1/missions/{mission_id}/cancel` changes the state only when the robot confirmed, or when it never had the mission. `GET /api/v1/missions` and `GET /api/v1/missions/{mission_id}`: any human role.
  - **One active mission per robot**, guaranteed by the partial unique index `missions_one_active_per_robot`. It is written by hand in the migration: Prisma 7 needs a preview feature to express it, and ignores it (the drift check stays clean).
  - **Every change of state is one conditional `UPDATE`** (`where state in ...`), so two writers cannot both win and a final state never changes.
  - **After a cut**, the robot's `hello` repairs its active mission: started, closed with its real outcome, or `FAILED lost_by_robot`. A mission that the robot has not confirmed yet is spared for 3 s, because its start may have crossed the `hello`.
  - `src/wiring/robot-missions.ts` connects it to the fleet, live-state and control modules, and gives the robots' reports to `MissionReportsService`.
- **5xx details:** hidden, except for `ExplainedHttpException`, an expected failure whose message was written for the caller.
- **Business routes** live under `/api/v1` (login, `auth/me`, robots, live state, emergency stop, manual driving, missions).

## Tests

| Command | Needs |
|---|---|
| `pnpm --filter @robofleet/backend test`: unit + in-process e2e with fake dependencies | nothing |
| `pnpm --filter @robofleet/backend test:int`: builds, migrates and seeds a PostgreSQL container, then runs `dist/main.js` against it and Redis (login with seeded users, `GET /auth/me` including a role changed in the database after login, schema drift check, robot registry over HTTP including concurrent registration, the Prisma robot repository, the live robot state with hashes written by the test in the worker's place, the emergency stop over a real WebSocket with its row in `control.commands`, also while that table is locked, missions with their unique index, concurrent writers and a backend restarted during a mission, manual driving with its two rows and no row per order, a 503 after Redis stops) | Docker |

Details: [testing strategy](../../docs/testing/testing-strategy.md).

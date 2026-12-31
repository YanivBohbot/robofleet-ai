# Security Architecture

> **Status:** Partly implemented. User login and roles (P1-06, 2026-12-07) is **implemented** as described in §2; the rest of the Phase 1 baseline is marked per item, and the control plane is implemented for the emergency stop, missions and the robot channel (§4, ADR-0026) and for manual driving (§4, ADR-0027). Last updated 2026-12-30. Decision record: [ADR-0011](adr/0011-security-model.md).
> **Disclaimer:** RoboFleet AI is a simulation and learning project. Its safety mechanisms are **simulated** and are not certified functional safety (ISO 13849 / IEC 61508 / ISO 10218).

## 1. Threat model (STRIDE, summary)

| Asset / flow | Threat | Mitigation | Phase |
|---|---|---|---|
| Operator login and API | Spoofing, credential stuffing | argon2id hashes, login rate limit, short-lived JWT; OIDC later | 1 / 5 |
| Teleop commands | Tampering, replay, unauthorized control | Session id + increasing sequence + `expires_at` + speed limits (§4, ADR-0027); RBAC; audit of who took control | 4 |
| Robot → platform telemetry | Spoofed robot identity, flooding | MVP: localhost-only Kafka (trusted sim). Target: per-robot credentials/mTLS at the Robotics Gateway, per-robot rate limits | 1 / 6 |
| Kafka | Unauthorized produce/consume | MVP: internal network only. Target: SASL_SSL with an ACL per service principal | 1 / 8 |
| Databases | Lateral movement | One DB user per service with schema-scoped grants; no shared credentials | 5 |
| AI assistant | Prompt injection, data exfiltration, excessive agency | Read-only tools, proposals only, retrieved text treated as untrusted, per-role retrieval filters, tool allow-lists | 7 |
| Operator's browser | A malicious page calls the local backend (DNS rebinding, cross-site requests) | `Host`, `Sec-Fetch-Site` and `Origin` check on every HTTP request and WebSocket upgrade (§2, implemented for the backend, not for the fleet agent) | 1 |
| Secrets | Leakage | `.env` gitignored; `.env.example` only. Phase 1 (implemented): the backend refuses the published example `JWT_SECRET`, and the seed refuses the published example seed passwords, unless `NODE_ENV=development`. `scripts/dev-secrets.mjs` replaces them in a local `.env` (§2). Other example values (PostgreSQL, Redis passwords) are not checked. AWS Secrets Manager later | 1 / 8 |
| Audit trail | Repudiation | Append-only audit tables; optional hash chaining | 4 |

## 2. Identity and roles

| Role | Can do |
|---|---|
| `ADMIN` | Everything, including registering or decommissioning robots, user management and taking over manual control from an operator (ADR-0027) |
| `FLEET_OPERATOR` | View, create/assign/cancel missions, take manual control and drive a robot, acknowledge alerts |
| `ROBOTICS_ENGINEER` | View everything including history and diagnostics, use the AI assistant; no teleop by default |
| `MAINTENANCE_ENGINEER` | View health and history, set robots to MAINTENANCE |
| `OBSERVER` | Read-only dashboards |
| `SIMULATOR` | Not a person: the simulator's service account. Register robots and open the robot channel, nothing else |

**Phase 1** (user login and roles (P1-06): **Implemented** where marked, each item proven by the backend tests):
- **Implemented:** `POST /api/v1/auth/login` issues an access JWT: HS256, 15 min, secret `JWT_SECRET` from env (at least 32 characters). Claims `sub` (user id), `role`, `iss = robofleet-backend`, `aud = robofleet-api`. Verification pins the algorithm (HS256), the issuer and the audience, so `alg: none`, another algorithm, another audience or an expired token gets 401.
- **Implemented:** passwords are hashed with argon2id (19 MiB, 2 passes, 1 lane: the OWASP profile). The password length is checked (8 to 256 characters) before any hashing. An unknown email and a wrong password get the same 401, and an unknown email still runs one verification against a dummy hash, so timing does not reveal which emails exist.
- **Implemented:** the login route is limited to 5 requests per 60 s per client IP (`@nestjs/throttler`, in-memory); the 6th gets 429 problem details with `Retry-After`.
- **Implemented:** seeded dev users, one per human role (`<role>@robofleet.local`), passwords from `SEED_<ROLE>_PASSWORD`. The seed refuses to run if one is missing or shorter than 12 characters. The code has no default password, but `.env.example` publishes dev-only values; the seed refuses them unless `NODE_ENV` is explicitly `development`, because the emails are public and a re-run overwrites existing hashes.
- **Implemented:** a seeded **service account** for the simulator, `simulator@robofleet.local`, password from `SEED_SIMULATOR_PASSWORD`, under the same seed rules. Since 2026-12-30 its role is `SIMULATOR` (it was ADMIN): `POST /api/v1/robots` and the robot channel, and 403 on every other authenticated route. A test calls every mounted route with this role. An existing database changes at the next `db:seed`, and a token issued before says ADMIN for up to 15 minutes. **Not done:** the simulator still reads the whole root `.env`, with `JWT_SECRET`, instead of a file with only its own variables.
- **Implemented** (2026-12-30): **requests from another site are refused** with a 403, before the guards and the login limit, on every HTTP route (health included) and at the WebSocket upgrade:
  - `Host` must be an IP address, `localhost` or a name of `BACKEND_ALLOWED_HOSTS` (the Helm chart sets the Service's name). This stops DNS rebinding, where a malicious page makes its own domain name point to 127.0.0.1 and the browser then takes the backend for the page's own server.
  - `Sec-Fetch-Site`, when present, must be `same-origin` or `none`. Otherwise any page could spend the 5 login attempts per minute that all local clients share. This header is not enough: old browsers never send it, and current ones do not send it to a plain `http` address that they do not trust, such as `http://0.0.0.0:3000`.
  - `Origin`, when present, must name the same host as `Host` (any port), or this machine (`localhost`, `127.0.0.0/8`, `::1`). `null` and malformed values are refused. Browsers send it with every cross-site POST and WebSocket upgrade, which covers the cases above. The loopback is accepted because Vite serves the dashboard on another port and rewrites only the `Host`: a page served by another local program therefore passes this check.
  - The simulator, the fleet agent and curl send neither header, and are accepted. So is a cross-site GET without both headers (an image or a link, from a browser that sends no `Sec-Fetch-Site`): it carries no token, so it reaches only the health routes.
  - One exception: a body that Nest cannot read (invalid JSON, more than 100 KB, unknown charset or compression) gets its own error first, a 4xx, because the body is parsed before this check. It has no correlation id and no log line, and it reaches no route and no login limit.
- **Implemented** (2026-12-30): `node scripts/dev-secrets.mjs` replaces the published `JWT_SECRET`, seed passwords and `SIM_API_PASSWORD` in the local `.env` with random values. `pnpm demo` warns while some are left. It does not touch `POSTGRES_PASSWORD` (PostgreSQL applies it only when its volume is created, so a new value would lock the backend out) nor `REDIS_PASSWORD`.
- **Implemented:** startup refuses a published example `JWT_SECRET` (the `.env.example` value) unless `NODE_ENV` is explicitly `development`. An unset `NODE_ENV` does not count as development here.
- **Implemented:** two global guards, in this order:
  1. `JwtAuthGuard` requires a valid Bearer token, else 401 with `WWW-Authenticate: Bearer`.
  2. `RolesGuard` checks the route's `@Roles(...)`, else 403.

  Only `@Public()` routes skip both: `/health/*` and login.
- **Fail-closed rule (implemented):** every non-public route must declare `@Roles(...)`. A route without it is denied to **every** role, `ADMIN` included (403, and a warning in the logs). A forgotten decorator therefore closes a route instead of opening it. `@Roles(...ALL_ROLES)` is the explicit way to say "any human role": it does not include `SIMULATOR`. `@Roles()` with an empty list denies everyone.
- **Not yet:** WebSocket connections of the dashboard authenticate in the handshake (Phase 3). The robot channel does (section 4).

**Known Phase 1 limitations** (accepted for a localhost-only MVP; revisit before any non-local exposure):
- **Login throttle is per client IP only.** Behind a reverse proxy every client shares the proxy's IP, so one attacker can lock everyone out, and distributed guessing is not limited. Before any non-local exposure: set Express `trust proxy` to the exact hop count and add a per-account limit stored in Redis.
- **argon2 cost is bounded per IP, not globally.** Each login verification holds 19 MiB for about 20 to 50 ms; many IPs together can still exhaust memory and CPU. A global concurrency cap on hashing would bound it.
- **The fleet agent (port 8100) accepts any `Host`.** The check above is in the backend only. The agent asks the backend who is calling for every question (`GET /api/v1/auth/me`), and caches nothing.
- **A new `.env` has the published secrets** until `node scripts/dev-secrets.mjs` is run. CI uses them on purpose.
- **No token revocation.** A token stays valid for its 15 minutes after logout, a password change or a role change, and the role is trusted from the token for that time. When user management ships: a `token_version` claim checked per request, or a per-request role lookup.
- **`JWT_SECRET` is checked for length (32+ characters), not entropy.** Generate it as 32 random bytes (the command is in `.env.example`).
- **The global guards do not cover WebSocket connections.** Nest guards run on message handlers, not on the connection itself. The robot channel therefore checks the token at the upgrade (section 4); a gateway for browsers will need its own check.
- **No rate limit on the `/api/v1/robots` and `/api/v1/missions` routes** (robot registry, P1-07, live state, P1-11, and missions, ADR-0026). Only the login (§2) and the manual driving routes (§4) are limited. Any authenticated caller can send list and get requests as fast as the server answers, and an ADMIN or the simulator's account can do the same with registrations. No route deletes a robot, so registrations can fill the registry for good: above 2,000 robots, `GET /robots/live` fails for the whole fleet (a request for one `site_id` still works below that number). Per-robot credentials (§3, later) are the real fix here too. Each registry request is bounded: `limit` ≤ 200, a body of at most 100 KB, and validation in linear time. `GET /robots/live` costs more: up to 11 keyset queries on the registry and one Redis pipeline of up to 2,000 `HGETALL`. Each mission request that passes the first checks leaves a row in `mission.missions` and at most two in `control.commands`, even when the robot refuses it, and nothing purges them yet. Before any non-local exposure: a per-user limit on the API, stored in Redis, with a tighter one on `/robots/live` and on missions, and never one on the emergency stop.
- **Live-state reads under a stalled Redis** (P1-11, security review L2). Each read times out after 1 s (503), but node-redis keeps a command it already wrote in its reply queue until Redis answers. If Redis stalls without dropping the connection, repeated snapshot requests grow that queue, and the `/health/ready` PING waits behind it. Fix before any load test: coalesce concurrent snapshot reads (single-flight) or cap the live reads in flight.
- **One warning per invalid live hash, per request** (P1-11, review L3). If the worker and the validator drift apart, every poll logs one line per robot. Fix with the dashboard's polling in production: one aggregated warning per request, or a per-robot dedupe window.
- **Read-only on Redis is enforced by code, not by the credential** (P1-11, review L4). The backend connects as the `default` user with the worker's password, so it could write `live:*`. Only `HGETALL` (live state) and `PING` (health) are called, and the Testcontainers test checks it with `INFO commandstats`. Fix in Phase 5 with per-service credentials: a Redis ACL user that can only read `live:v1:robot:*`, plus the connection commands node-redis needs (`HELLO`, `CLIENT SETINFO`, `PING`).
- **The database has no CHECK constraints on robot formats.** The API layer enforces `serial_number`, `model`, `site_id` and the version patterns (ASCII only, bounded length; openapi `RegisterRobotRequest`), and the capability enum. In PostgreSQL only the enum types, the primary key and the unique serial are enforced. The fleet module is the only writer, so this holds as long as nothing else writes `fleet.robots`. Add CHECK constraints if a second writer (a backfill, a script) ever appears.
- **Schema ownership is enforced in code, not by the database.** The backend uses one PostgreSQL user for every schema. ESLint keeps each module on its own Prisma models (`prisma.user` is an error in `fleet`, `prisma.robot` in `auth`). It also forbids `$queryRawUnsafe` and `$executeRawUnsafe`, and the fleet repository only receives the `robot` delegate. A tagged `$queryRaw` could still reach another schema. Per-schema database roles with grants on their own schema only are Phase 5 (data-architecture.md §1).

**Phase 5:** an OIDC provider (Keycloak, about 0.5–1 GB RAM) with RS256/JWKS, refresh tokens, and resource-level scoping by `site_id`.

## 3. Service-to-service

| Phase | Mechanism |
|---|---|
| MVP | Shared trust boundary: the Docker network plus localhost-bound ports. The simulator uses a **service account** with its own role, `SIMULATOR` (password login, credentials from env). |
| P5 | Client-credentials JWT per service (OIDC) and mTLS between services (evaluate a service mesh vs app-level TLS) |
| P8 | Kafka SASL_SSL (SCRAM or mTLS) with an ACL per principal, e.g. `telemetry-worker` can read `robot.telemetry.v1` and write `robot.lifecycle.v1` |

## 4. Command security (Phase 4)

**Implemented** for the emergency stop, its reset and missions ([ADR-0026](adr/0026-robot-command-channel.md)):
- **Opening the channel:** the `Host`, `Sec-Fetch-Site` and `Origin` check of §2 runs first (403). Then the Bearer token is checked before the WebSocket upgrade is accepted, and only the simulator's service account (`ROBOT_CHANNEL_EMAIL`) passes: 401 without a valid token, 403 for any other account, even an ADMIN. A token in the URL is refused. A refusal is logged without the token.
- **Robot messages are untrusted:** each one is validated against its contract. An invalid one, one above 512 KB, or no `hello` within 5 seconds closes the connection; the log names the failed field, never the content. A connection can only speak for the robots it holds.
- **Sending a command:** `ADMIN` or `FLEET_OPERATOR`. Every command has a unique id, expires after 2 seconds and is checked again by the robot. A reset or a mission requested before an emergency stop is never sent after it, even when that stop was reset meanwhile.
- **Missions:** creating and cancelling need `ADMIN` or `FLEET_OPERATOR`; every role can read them. A robot can only end its own mission, and a final state never changes. The AI assistant has no tool for them. **Limit:** if a cancellation overtakes a slow start and the automatic cancellation that follows also fails, the robot finishes a mission that is closed here. An error log says so, and the emergency stop still works.
- **Audit:** every command is stored in `control.commands`. An emergency stop never waits for the database; if its row cannot be written, error logs carry who asked what and the robot's answer. An automatic `CANCEL_MISSION` is stored under the creator of the mission; a warning in the logs marks it as automatic.
- **Limit:** the token is checked when the connection opens, not after. An open connection outlives its 15-minute token and a deleted account, until it closes.
- **Accepted:** `command_result` messages have no flood limit. Only the simulator's account can send them.
- **Residual risk: a stolen simulator password.** The narrow role (§2) does not cover this account's own rights. A second connection with this password that names the robots in its `hello` takes them over: they belong to the last `hello` (the log warns). It then receives their commands and can answer them. **An operator could read that a robot is stopped when it is still moving.** The real fix is one credential per robot (Proposed, Phase 6, Robotics Gateway).

**Implemented** for manual driving ([ADR-0027](adr/0027-manual-driving.md)): the backend and the simulator check the orders, and the dashboard panel only sends them. A motion order moves the robot only if **all** of these checks pass:

| Check | Backend | Robot |
|---|---|---|
| The JWT is valid, and the role is `FLEET_OPERATOR` or `ADMIN`, on every order | yes | no: it does not know users |
| The caller owns the session, and the session is the current one of the robot | yes | the session only |
| `sequence` is greater than the last one (replay protection) | yes | yes |
| The order is not expired (500 ms after the backend received it) | sets the time | yes |
| At most 1.0 m/s and 1.5 rad/s, finite numbers | yes (400) | yes |
| No emergency stop | yes: a stop ends the session at once | yes |
| At most 30 orders per second for one session | yes (429) | no |

Taking and releasing control are limited too: 10 of these requests in 10 seconds for one user, then 429. Otherwise an operator who takes the same robot again and again could block the takeover of an ADMIN and fill `control.commands`. The emergency stop is never limited.

- **Who holds control:** one user per robot, in the memory of the backend process. An `ADMIN` may take over from a `FLEET_OPERATOR`, never from another `ADMIN`. No lease in PostgreSQL (ADR-0027, decision 9). The role is the one of the JWT: a role removed in the database still counts until the token ends (15 minutes at most).
- **Strict input:** an invalid `drive` message would make the simulator close the channel of all its robots, emergency stop included. So the backend validates every field, and sends its own copy of the session id.
- **Audit:** `START_MANUAL` and `END_MANUAL` are stored in `control.commands` with their `session_id`. Motion orders are not stored, and a successful one writes no request line in the logs; a refused one does. The backend never sends one of these commands by itself: after an unconfirmed start, the robot stands still and ends the session after 5 s.
- **Limit:** a session that ends by itself (silence, emergency stop, takeover) is a line in the logs, not a row in the database.

The emergency stop needs **no control of the robot**: any `ADMIN` or `FLEET_OPERATOR` may send it, and it is always audited. Stopping is always allowed. Moving requires authority.

## 5. Input validation

- REST: DTO validation with class-validator (decided in Phase 1), through one global `ValidationPipe` with whitelisting. Unknown fields are rejected (400) on **every** request body, not only on commands. **Implemented** (user login and roles, P1-06).
- Events: JSON Schema validation at the consumer. Invalid events go to the DLQ and are never partially applied. **Implemented** for the telemetry worker (Phase 2 step H4, `dlq.telemetry-ingest`). The DLQ record keeps the untrusted original bytes unchanged (it is not validated, on purpose), so a DLQ reader must treat its value as untrusted input. Its `error.message` header is the worker's own reason (capped at 512 printable ASCII characters, never the payload, never a server reply that could name keys), and original headers that reuse a DLQ header name are dropped, so a producer cannot forge the error headers. A DLQ'd record can no longer stop the worker (security review of H4): headers it cannot read are dropped and flagged instead of crashing the poll loop, and a letter too large for the DLQ (a compressed record that decompresses to megabytes) goes as a stub without its value. Conversely, a Redis error that refuses every record (`NOPERM`, a Lua bug) halts the worker instead of draining the stream into the DLQ. `TELEMETRY_DLQ_TOPIC` must be a `dlq.` topic.
- Payload size limits on HTTP and on Kafka (`message.max.bytes`). Raw video never goes through Kafka.

**Telemetry dedupe residual risks** (Phase 2 step H3, security review of 2026-12-22; Kafka has no authentication or ACLs until Phase 8, so any process that reaches the broker can produce telemetry):
- **Cross-robot suppression is closed:** the dedupe mark is `dedupe:v1:{robot_id}:{event_id}` and holds a digest of (robot_id, boot_epoch, sequence, occurred_at). A forged event that reuses another robot's id gets another key; one that reuses an id of the same robot with other content is processed and counted as `records_id_collision`.
- **Same-robot spoofing remains:** a producer that sends a robot's own event, byte for byte or with the same identity fields, before the real one makes the genuine copy a duplicate. Event ids are predictable (seeded simulator, boot epoch in every payload). Only Kafka SASL_SSL with an ACL per producer (§3, Phase 8), and per-robot credentials at the Robotics Gateway (Phase 6), close it.
- **Filling Redis through marks** (low): about 800 forged events/s with fresh ids (at the measured ~185 bytes per mark) fill the 128 MB `maxmemory` at the default 900 s TTL. Redis then answers `OOM` (`noeviction`), and the worker retries, halts and restarts in a loop, writing duplicate history documents, never losing one; it recovers once the marks expire. Mitigations, Phase 8: an alert on Redis `used_memory`, per-producer quotas on the broker.

**Liveness watermark residual risks** (Phase 2 step H5, security review of 2026-12-23, [ADR-0022](adr/0022-liveness-monitor-and-lifecycle-events.md)). The liveness monitor judges every robot against ONE event-time watermark per worker instance, built from the records it consumes, so **one untrusted record controls it for the whole fleet**:
- **A far-future `occurred_at`** in the current boot epoch pushes the watermark ahead: every other robot then looks silent and is marked STALE, then OFFLINE, until real time catches up (a false outage on the dashboard, and lifecycle events once H6 exists).
- **A forged, higher `boot_epoch`** with a chosen `occurred_at` resets the watermark to that time. Every genuine record then counts as an older epoch and never moves it again; only the wall-clock fallback does. With a forged time far in the past, every genuine `last_seen` score looks newer than the watermark, so robots that really died stay ONLINE; with a time near the genuine ones, the fleet drifts to STALE and OFFLINE on wall-clock time.
- **Detection only, implemented:** the worker logs at WARNING, with the `robot_id`, every boot-epoch reset (old and new epoch, old and new watermark) and every record that moves the watermark forward by more than `LIVENESS_OFFLINE_AFTER_S` at once.
- **Closed only by authenticated producers:** Kafka SASL_SSL with an ACL per producer (§3, Phase 8) and per-robot credentials at the Robotics Gateway (Phase 6). Stronger rules in the monitor, **owner decisions, not implemented:** a quorum of distinct robots before an epoch reset; a robust statistic instead of the maximum (for example the median of the robots' latest `occurred_at`); a cap on the robot -> partition map (a flood of forged robot ids grows it, and each one costs a compare-and-set per round once silent).
- **A robot whose last heartbeat was already committed** stays ONLINE in Redis until it sends again after a worker restart, a rebalance or a revoke (the monitor only judges robots it consumed itself). Since 2026-12-29 the backend reports it as STALE when its state was not written for more than 10 s, which also covers a stopped worker (ADR-0022).

## 6. AI-specific controls (Phase 7)

- Agents call **domain APIs** (or narrow MCP tools that wrap them), never databases directly. Tools are read-only by default. Two exceptions in the fleet agent: a maintenance work order, written after a human approves ([ADR-0020](adr/0020-maintenance-proposals-human-approval.md)), and the user's own display preferences, written without approval but only when code finds the request in the user's message ([ADR-0024](adr/0024-user-display-preferences.md), Proposed).
- `propose_mission_reassignment` creates a *Proposal* record. A human approves it, and the normal Mission/Control validation then runs it.
- There is **no tool that issues motion commands**. This is enforced by the tool registry, not by prompting.
- RAG documents carry `source`, `classification` and `simulated: true|false` metadata. Retrieval filters by the caller's role. Retrieved text sits in a delimited, untrusted section of the prompt.
- Execution limits: max steps, tokens and wall time per workflow. Every tool call is logged with its `correlation_id`.

## 7. Operational security baseline (Phase 1)

- Infrastructure ports bound to `127.0.0.1`. Containers run as non-root, with read-only filesystems where possible.
- `@nestjs/throttler` rate limits (in-memory in Phase 1, Redis-backed when scaled out). **Implemented** on login only (user login and roles, P1-06): 5 requests per 60 s per client IP, no per-account limit yet. Manual driving has its own limits, per session and per user, in the memory of the backend (§4). Other routes are not rate-limited yet.
- Security headers (helmet): **Proposed**.
- **No CORS, on purpose** (implemented): the backend sends no CORS header, and the dashboard calls it on its own origin, through the Vite proxy or the Gateway. Requests from another site are refused (§2).
- Dependency scanning in CI (`pnpm audit`, `pip-audit` / `uv` equivalent; verify in Phase 1).
- Supply-chain exception (2026-12-07): a scoped pnpm override forces `effect` 3.22.6 under `@prisma/config` 7.10.1 to clear the high advisory GHSA-7589-6fvf-x4pw, which Prisma's exact pin would otherwise bring in. Reasons, verification and exit condition: [ADR-0014](adr/0014-toolchain-version-pins.md) (update "`effect` override"). Review by 2027-01-15.
- Supply-chain exception (2026-12-23): a scoped pnpm override forces `mysql2` 3.27.0 under `prisma` 7.10.1 to clear the high advisory GHSA-f763-mv98-7rv9, which Prisma's exact pin would otherwise bring in. We use PostgreSQL, so `mysql2` never runs. Reasons, verification and exit condition: [ADR-0014](adr/0014-toolchain-version-pins.md) (update "`mysql2` override"). Review by 2027-01-15.
- Supply-chain exception (2026-12-31): a scoped pnpm override forces `ws` 8.23.4 under `@nestjs/platform-ws` 12.7.3 to clear four high denial-of-service advisories. Unlike the two above, this package runs in the backend (the robot channel). Reasons, verification and exit condition: [ADR-0014](adr/0014-toolchain-version-pins.md) (update "`ws` override"). Review by 2027-01-15.

# ADR-0011: Security model: minimal JWT + RBAC now, OIDC and mTLS later

- **Status:** Accepted (2026-12-06)
- **Date:** 2026-12-06
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 1 (baseline), 4 (commands), 5 (OIDC, service auth), 8 (Kafka ACLs)
- **Implementation status (2026-12-07):** user login and roles (P1-06) **implemented**: seeded users (5 roles), argon2id, 15-minute HS256 JWTs, global auth guard + fail-closed `RolesGuard`, login throttling (5/min per IP), DTO validation, startup refusal of the published example `JWT_SECRET` outside development, and the seed's refusal of the published example seed passwords outside development. Simulator connected to the platform (P1-09) adds the simulator's **service account**: `simulator@robofleet.local`, role ADMIN, password from `SEED_SIMULATOR_PASSWORD`, same seed rules. It logs in like a user (no separate token type yet); ADMIN was broader than robot registration needs: replaced on 2026-12-30, see the amendment below. **Not yet:** the WebSocket handshake (Phase 3). The acceptance criterion "an `OBSERVER` gets 403 on `POST /robots`" is proven by the e2e suite against a test-only route until P1-07 adds the real one.

## Context and problem
The brief requires authentication, RBAC and command security. Retrofitting authorization after endpoints exist is costly and error-prone.

## Decision
- **Phase 1:**
  - An `auth` module with seeded users (5 roles), argon2id hashes, and 15-minute HS256 JWTs from an env secret.
  - A `RolesGuard` on every route except health; JWT on the WebSocket handshake.
  - Throttling, DTO validation, localhost-bound infra ports, non-root containers.
  - A service account for the simulator's robot registration (password login; implemented in P1-09 with the ADMIN role, since 2026-12-30 with its own role `SIMULATOR`).
  - Startup refuses default secrets outside development. Implemented (P1-06) narrowly: the backend refuses the published example `JWT_SECRET` and the seed refuses the published example seed passwords unless `NODE_ENV=development`. Other example values (PostgreSQL, Redis) are not checked.
- **Target:** OIDC (Keycloak) with RS256/JWKS, site-scoped authorization, service-to-service client credentials and mTLS, Kafka SASL_SSL with per-service ACLs, per-robot credentials at the Robotics Gateway, signed and replay-protected commands, AWS Secrets Manager.

Details: [security-architecture.md](../security-architecture.md).

## Amendment (2026-12-30): simulator role, requests from other sites, published secrets
**Status: Implemented.** Three gaps found by the security audit of 2026-12-28 (finding F3).

1. **A sixth role, `SIMULATOR`,** for the simulator's service account only. It may call `POST /api/v1/robots` and open the robot channel, which checks the account, not the role (ADR-0026). Every other authenticated route answers 403, reads included. `ALL_ROLES` still means the five human roles, so a new route is closed to the simulator unless it names the role.
   - An existing database changes at the next `db:seed`.
   - A token issued before that still says ADMIN until it expires (15 minutes at most).
   - Upgrade and rollback: a backend older than this change does not know the role. Once the seed has run, that backend refuses the simulator until it is upgraded, or until its own seed runs again. In Kubernetes the seed runs just before the new pods start, so the simulator can be refused for that short time.
2. **The backend refuses requests that come from another site**, with a 403, before any guard. It accepts a `Host` that is an IP address, `localhost` or a name of `BACKEND_ALLOWED_HOSTS`: with DNS rebinding, a malicious page reaches 127.0.0.1 under its own domain name, and the `Host` shows it. It also refuses a `Sec-Fetch-Site` other than `same-origin` or `none`, and an `Origin` that is neither the same host nor this machine, so another site cannot spend the shared login attempts. Both are needed: browsers do not send `Sec-Fetch-Site` to every address. The same check runs at the WebSocket upgrade.
   - 403 and not 421 (Misdirected Request): 421 invites the client to try again on another connection, and does not describe a cross-site request.
   - No CORS and no list of origins: the dashboard is served from the same origin as the API.
3. **`node scripts/dev-secrets.mjs`** replaces the published values of `JWT_SECRET`, the seed passwords and `SIM_API_PASSWORD` in a local `.env`. `pnpm demo` warns while some are left. `POSTGRES_PASSWORD` (applied only when the volume is created) and `REDIS_PASSWORD` are not replaced.

**Limits:** a stolen simulator password still allows false command confirmations and a full registry (security-architecture.md §2 and §4); per-robot credentials are the fix, later. The fleet agent (port 8100) still accepts any `Host`. A new `.env`, and the one of CI, has the published values until the script is run.

## Alternatives
- **Keycloak from day 1:** realistic, but costs RAM and time before the MVP.
- **No auth until Phase 4:** fast, but every endpoint then needs retrofitting.
- **API keys only:** no user roles.

## Consequences
- **Pros:** role checks exist from the first endpoint; moving to OIDC only swaps token verification.
- **Cons:** the hand-rolled login is replaced later.
- **Risks:** dev secrets leaking into other environments. Mitigated, for `JWT_SECRET` and the seed passwords only, by the startup and seed checks, and on a dev machine by `scripts/dev-secrets.mjs`.

## Acceptance criteria
An `OBSERVER` gets 403 on `POST /robots`. Unauthenticated WebSocket connections are refused. Phase 4: expired or replayed commands are rejected.

# ADR-0011: Security model: minimal JWT + RBAC now, OIDC and mTLS later

- **Status:** Accepted (2026-12-06)
- **Date:** 2026-12-06
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 1 (baseline), 4 (commands), 5 (OIDC, service auth), 8 (Kafka ACLs)
- **Implementation status (2026-12-07):** user login and roles (P1-06) **implemented**: seeded users (5 roles), argon2id, 15-minute HS256 JWTs, global auth guard + fail-closed `RolesGuard`, login throttling (5/min per IP), DTO validation, startup refusal of the published example `JWT_SECRET` outside development, and the seed's refusal of the published example seed passwords outside development. Simulator connected to the platform (P1-09) adds the simulator's **service account**: `simulator@robofleet.local`, role ADMIN, password from `SEED_SIMULATOR_PASSWORD`, same seed rules. It logs in like a user (no separate token type yet); ADMIN is broader than robot registration needs, and a narrower role is future work. **Not yet:** the WebSocket handshake (Phase 3). The acceptance criterion "an `OBSERVER` gets 403 on `POST /robots`" is proven by the e2e suite against a test-only route until P1-07 adds the real one.

## Context and problem
The brief requires authentication, RBAC and command security. Retrofitting authorization after endpoints exist is costly and error-prone.

## Decision
- **Phase 1:**
  - An `auth` module with seeded users (5 roles), argon2id hashes, and 15-minute HS256 JWTs from an env secret.
  - A `RolesGuard` on every route except health; JWT on the WebSocket handshake.
  - Throttling, DTO validation, localhost-bound infra ports, non-root containers.
  - A service account for the simulator's robot registration (ADMIN, password login; implemented in P1-09).
  - Startup refuses default secrets outside development. Implemented (P1-06) narrowly: the backend refuses the published example `JWT_SECRET` and the seed refuses the published example seed passwords unless `NODE_ENV=development`. Other example values (PostgreSQL, Redis) are not checked.
- **Target:** OIDC (Keycloak) with RS256/JWKS, site-scoped authorization, service-to-service client credentials and mTLS, Kafka SASL_SSL with per-service ACLs, per-robot credentials at the Robotics Gateway, signed and replay-protected commands, AWS Secrets Manager.

Details: [security-architecture.md](../security-architecture.md).

## Alternatives
- **Keycloak from day 1:** realistic, but costs RAM and time before the MVP.
- **No auth until Phase 4:** fast, but every endpoint then needs retrofitting.
- **API keys only:** no user roles.

## Consequences
- **Pros:** role checks exist from the first endpoint; moving to OIDC only swaps token verification.
- **Cons:** the hand-rolled login is replaced later.
- **Risks:** dev secrets leaking into other environments. Mitigated, for `JWT_SECRET` and the seed passwords only, by the startup and seed checks.

## Acceptance criteria
An `OBSERVER` gets 403 on `POST /robots`. Unauthenticated WebSocket connections are refused. Phase 4: expired or replayed commands are rejected.

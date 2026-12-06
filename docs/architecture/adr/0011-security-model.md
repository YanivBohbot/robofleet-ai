# ADR-0011: Security model: minimal JWT + RBAC now, OIDC and mTLS later

- **Status:** Accepted (2026-12-06)
- **Date:** 2026-12-06
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 1 (baseline), 4 (commands), 5 (OIDC, service auth), 8 (Kafka ACLs)

## Context and problem
The brief requires authentication, RBAC and command security. Retrofitting authorization after endpoints exist is costly and error-prone.

## Decision
- **Phase 1:**
  - An `auth` module with seeded users (5 roles), argon2id hashes, and 15-minute HS256 JWTs from an env secret.
  - A `RolesGuard` on every route except health; JWT on the WebSocket handshake.
  - Throttling, DTO validation, localhost-bound infra ports, non-root containers.
  - A service token for the simulator's robot registration.
  - Startup refuses default secrets outside development.
- **Target:** OIDC (Keycloak) with RS256/JWKS, site-scoped authorization, service-to-service client credentials and mTLS, Kafka SASL_SSL with per-service ACLs, per-robot credentials at the Robotics Gateway, signed and replay-protected commands, AWS Secrets Manager.

Details: [security-architecture.md](../security-architecture.md).

## Alternatives
- **Keycloak from day 1:** realistic, but costs RAM and time before the MVP.
- **No auth until Phase 4:** fast, but every endpoint then needs retrofitting.
- **API keys only:** no user roles.

## Consequences
- **Pros:** role checks exist from the first endpoint; moving to OIDC only swaps token verification.
- **Cons:** the hand-rolled login is replaced later.
- **Risks:** dev secrets leaking into other environments. Mitigated by the startup validation.

## Acceptance criteria
An `OBSERVER` gets 403 on `POST /robots`. Unauthenticated WebSocket connections are refused. Phase 4: expired or replayed commands are rejected.

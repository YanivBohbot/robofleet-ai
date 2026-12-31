# 03. Login, JWT and the five roles

The backend first refuses any request that comes from another site (a foreign `Host` or `Origin`, or a `Sec-Fetch-Site` that is neither `same-origin` nor `none`) with a 403; the picture does not show this step. A user signs in with email and password on `POST /api/v1/auth/login`, a public route limited to 5 attempts per 60 s per client IP. The backend checks the password against an argon2id hash in `identity.users`. An unknown email and a wrong password give the same error. It answers with an access token (JWT, HS256, 15 minutes, subject and role) and the role. The dashboard keeps the session in React state only, then shows the tabs of that role. Those tabs are a convenience, not a security control: every API call carries the Bearer token through two global guards. `JwtAuthGuard` answers 401 for any token problem. `RolesGuard` answers 403 when the role is not allowed, and it denies any route that declares no roles (fail closed).

![Login, JWT and role-based tabs](./03-auth-and-roles.svg)

Interactive viewer (download the HTML and open it in a browser; GitHub shows it as source): [03-auth-and-roles.html](./03-auth-and-roles.html)

```mermaid
flowchart TB
  U["User: email + password"] -->|"1. sign in"| L["Login screen"]
  L -->|"2. POST /api/v1/auth/login"| A["Auth module, 5 tries per 60 s per IP"]
  A -->|"3. verify argon2id"| DB[("identity.users")]
  A -->|"4. JWT HS256 15 min + role"| S["Dashboard shell: tabs from the role"]
  S --> T1["ADMIN: Overview, Operations, Maintenance, Diagnostics, Registry"]
  S --> T2["FLEET_OPERATOR: Overview, Operations"]
  S --> T3["MAINTENANCE_ENGINEER: Overview, Maintenance"]
  S --> T4["ROBOTICS_ENGINEER: Overview, Diagnostics"]
  S --> T5["OBSERVER: Overview only"]
  S -->|"5. every call: Bearer JWT"| G["JwtAuthGuard then RolesGuard"]
  G -->|"401 bad token, 403 wrong role"| S
  G -->|"6. allowed"| API["API routes"]
```

## Roles, tabs and endpoints

| Role | Tabs (home tab first) | Backend access |
|---|---|---|
| `ADMIN` | Overview (home), Operations, Maintenance, Diagnostics, Registry | Every GET, plus `POST /api/v1/robots` (register a robot) and the robot commands |
| `FLEET_OPERATOR` | Operations (home), Overview | Every GET, plus the robot commands |
| `MAINTENANCE_ENGINEER` | Maintenance (home), Overview | Every GET |
| `ROBOTICS_ENGINEER` | Diagnostics (home), Overview | Every GET |
| `OBSERVER` | Overview (home) | Every GET |
| `SIMULATOR` (service account, not a person) | None | `POST /api/v1/robots` and the robot channel only |

The robot commands are the missions (`POST /api/v1/missions`, and `/cancel`), manual driving (`/manual-control`) and the emergency stop (`/emergency-stop`, and `/reset`).

The GET routes are `GET /api/v1/robots`, `GET /api/v1/robots/{robot_id}`, `GET /api/v1/robots/live`, `GET /api/v1/robots/{robot_id}/live`, `GET /api/v1/missions`, `GET /api/v1/missions/{mission_id}` and `GET /api/v1/auth/me`. All of them declare `@Roles(...ALL_ROLES)`, the five human roles. Only `/health/live` and `/health/ready` and the login route are public. The seed creates one account per human role (the role in lowercase with `_` turned into `-`, for example `fleet-operator@robofleet.local`) plus the simulator's service account with the `SIMULATOR` role.

## Status

| Element | Status |
|---|---|
| Login, argon2id, JWT HS256, global JwtAuthGuard + RolesGuard, login rate limit, role-based tabs | Implemented |
| No refresh token: when the token expires, the next call gets a 401 and the session ends | Implemented (by design for Phase 1) |
| OIDC identity, leases and control-plane authorization (ADR-0011, Phases 4-5) | Proposed |

## Source of truth

- [apps/backend/src/common/auth/roles.ts](../../apps/backend/src/common/auth/roles.ts), [auth.decorators.ts](../../apps/backend/src/common/auth/auth.decorators.ts)
- [apps/backend/src/modules/auth/adapters/http/auth.controller.ts](../../apps/backend/src/modules/auth/adapters/http/auth.controller.ts), [jwt-auth.guard.ts](../../apps/backend/src/modules/auth/adapters/http/jwt-auth.guard.ts), [roles.guard.ts](../../apps/backend/src/modules/auth/adapters/http/roles.guard.ts)
- [apps/backend/src/modules/auth/adapters/jwt-access-token.service.ts](../../apps/backend/src/modules/auth/adapters/jwt-access-token.service.ts), [argon2-password-hasher.ts](../../apps/backend/src/modules/auth/adapters/argon2-password-hasher.ts), [application/login.service.ts](../../apps/backend/src/modules/auth/application/login.service.ts), [application/seed-accounts.ts](../../apps/backend/src/modules/auth/application/seed-accounts.ts), [auth.module.ts](../../apps/backend/src/modules/auth/auth.module.ts)
- [apps/backend/src/modules/fleet/adapters/http/robots.controller.ts](../../apps/backend/src/modules/fleet/adapters/http/robots.controller.ts), [live-state.controller.ts](../../apps/backend/src/modules/live-state/adapters/http/live-state.controller.ts), [missions.controller.ts](../../apps/backend/src/modules/mission/adapters/http/missions.controller.ts), [emergency-stop.controller.ts](../../apps/backend/src/modules/control/adapters/http/emergency-stop.controller.ts), [manual-control.controller.ts](../../apps/backend/src/modules/control/adapters/http/manual-control.controller.ts), [health.controller.ts](../../apps/backend/src/modules/health/health.controller.ts), [prisma/schema.prisma](../../apps/backend/prisma/schema.prisma)
- [apps/dashboard/src/app/views.ts](../../apps/dashboard/src/app/views.ts), [auth/AuthContext.tsx](../../apps/dashboard/src/auth/AuthContext.tsx), [app/Dashboard.tsx](../../apps/dashboard/src/app/Dashboard.tsx)
- [security-architecture.md](../architecture/security-architecture.md)

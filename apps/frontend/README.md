# @robofleet/frontend

> **Status:** Thin Phase 3 dashboard **implemented** (2026-12-09, in review): login, fleet table, warehouse map, robot detail and the assistant chat panel. It polls the REST API. The chat panel is coded against the AI assistant's contract, served since 2026-12-14 by the Strands fleet agent (`services/fleet-agent/src/robofleet_fleet_agent/api/schemas.py`: same route, port and fields; the earlier LangChain assistant was removed). Its unit tests use a mocked API; a live check of the panel against the fleet agent is not recorded yet. The WebSocket gateway of [ADR-0010](../../docs/architecture/adr/0010-realtime-websocket-fanout.md), teleop and the Zustand live store are still **proposed**.

A single-page operations console for the simulated warehouse-1 fleet. It runs on React 19, Vite 8, TypeScript strict, TanStack Query 5 and plain CSS. There is no router and no UI kit.

## Run

The dashboard needs the stack running: `pnpm infra:up`, then the backend on 127.0.0.1:3000 (migrated and seeded, see [apps/backend](../backend/README.md)) and the telemetry worker. The simulator publishes the moving robots:

```bash
uv run --env-file .env robofleet-telemetry-worker
uv run --env-file .env robofleet-sim robotics/python-simulator/scenarios/warehouse-1.yaml --sink kafka --duration-s 600 --real-time-factor 1
pnpm --filter @robofleet/frontend dev        # http://127.0.0.1:5173
```

Log in with a seeded user, for example `observer@robofleet.local` with `SEED_OBSERVER_PASSWORD` from the root `.env`.

| Script | What it does |
|---|---|
| `dev` | Vite dev server on **127.0.0.1:5173** (strict port, never `localhost`) |
| `build` | `tsc`, then a production bundle in `dist/` |
| `typecheck` | `tsc` over `src/`, `e2e/` and the configs |
| `test` | Vitest unit and component tests (jsdom). The root `pnpm test` runs it |
| `test:e2e` | Playwright smoke test against the running stack (not in `pnpm test`, not in CI) |

### Ports and proxy

The browser only talks to the Vite server. Vite proxies two prefixes, so every call is same-origin and the backend needs no CORS configuration:

| Prefix | Target | Service |
|---|---|---|
| `/api` | `http://127.0.0.1:3000` | NestJS backend (`apps/backend`) |
| `/assistant` | `http://127.0.0.1:8100` | AI assistant, the Strands fleet agent (`services/fleet-agent`). The path is forwarded unchanged: `/assistant/v1/chat` |

The proxy exists only in `vite dev`. A production deployment needs a reverse proxy with the same two routes (Phase 8).

## What it shows

- **Login.** `POST /api/v1/auth/login`. The 401 and 429 answers get readable messages.
- **Header.** The role, how long ago the last snapshot arrived (your clock against your clock), and the simulated clock of the newest robot.
- **Floor map.** An SVG of the 40 x 25 m floor from [warehouse-1.yaml](../../robotics/python-simulator/scenarios/warehouse-1.yaml). The constants are copied in `src/fleet/mapGeometry.ts`.
  - Map frame REP-103: x east, y north. The y axis is flipped for SVG, and a heading arrow is drawn from `yaw_rad`.
  - Robots are coloured by operational status. A text legend is always shown, plus a dashed outline when a robot is possibly stale.
  - A robot can be selected by click or with Enter or Space.
- **Fleet table.** Connectivity, status, battery, temperature, mission progress, and last seen on the sim clock.
- **Robot detail.** The selected robot's full live state, read from the same snapshot. Units are labelled (m, rad, °C, %).
- **Assistant.** `POST /assistant/v1/chat` with the same bearer token.
  - It sends the last 10 turns as history.
  - Refused answers have their own style and label. `tools_used` is shown under each answer.
  - The 429 and 502/503/504 answers get friendly messages.
  - Answers are always rendered as plain text.

## Tests

```bash
pnpm --filter @robofleet/frontend test       # Vitest + Testing Library, mocked fetch
```

The unit and component tests cover:

- the map transform (y flip, bounds, heading);
- formatting and the relative age;
- the table rendered from a snapshot fixture;
- the response parsers;
- login error handling;
- 401 → back to login;
- the 503 banner;
- the chat panel: the refused style, `tools_used`, the 429/503 messages, an answer that contains `<img onerror>` rendered as text, and the history limit.

The Playwright smoke test logs in through the UI, expects 5 robots in the table and on the map, and expects a value to change within 5 s. It needs the full stack and the simulator running, and it reads credentials from the environment only. It is skipped when they are absent:

```bash
pnpm --filter @robofleet/frontend exec playwright install chromium   # once
E2E_EMAIL=observer@robofleet.local E2E_PASSWORD=... pnpm --filter @robofleet/frontend test:e2e
```

Playwright starts the Vite dev server itself, or reuses one already running. It has no retries, because login is rate-limited to 5 attempts per minute per IP. Traces and videos are off, so the typed password is never recorded.

## Limitations (honest status)

- **Polling, not WebSocket.** `GET /api/v1/robots/live` runs every second with TanStack Query: `refetchInterval: 1000` and `retry: false`.
  - It never polls in a background tab (TanStack's default).
  - A failed poll keeps the last snapshot on screen under an error banner.
  - That is at most 1 UI update per second per robot. The WebSocket fan-out with conflation (ADR-0010) is still proposed.
- **The token is in memory only.** It lives in React state, never in localStorage or sessionStorage. Reloading the page logs you out. There is no refresh token, so after 15 minutes (`expires_in_s`) the next call gets a 401 and the login screen comes back.
- **Simulated time.**
  - `last_seen_at` is the simulator's clock (scenario epoch 2026-01-01), not wall-clock time, so the UI never compares it with your clock.
  - Each robot's age is measured against the newest `last_seen_at` in the snapshot. A robot more than 5 s behind is flagged as possibly stale.
  - Phase 1 never reports STALE or OFFLINE, so this is the only staleness signal.
- **Simulator restarts freeze the live state.** The telemetry worker's sequence guard ignores a restarted simulator until its counter passes the stored one (backlog P2-09), which takes about as long as the previous run lasted. The dashboard keeps showing the old snapshot: the ages stay frozen and nothing moves.
- **The map is fixed to warehouse-1.** The floor plan is copied from the scenario, because the API does not serve site maps yet.
- **Simulation only.** This is not a certified safety system, and the UI says so. The assistant is read-only and cannot command robots.
- **No React-specific lint rules.** `eslint-plugin-react-hooks` is not installed (no dependency without approval). Hook dependency arrays are reviewed by hand.

# @robofleet/frontend

> **Status:** Thin Phase 3 dashboard **implemented** (2026-12-09, in review): login, fleet table, warehouse map, robot detail and the assistant chat panel. It polls the REST API. A lazy-loaded 3D floor view was **implemented** on 2026-12-10 (in review). A visual refresh (one-screen layout, KPI strip, chat redesign) was **implemented** on 2026-12-10 (in review). The chat panel is coded against the AI assistant's contract, served since 2026-12-14 by the Strands fleet agent (`services/fleet-agent/src/robofleet_fleet_agent/api/schemas.py`: same route, port and fields; the earlier LangChain assistant was removed). Its unit tests use a mocked API; a live check of the panel against the fleet agent is not recorded yet. The WebSocket gateway of [ADR-0010](../../docs/architecture/adr/0010-realtime-websocket-fanout.md), teleop and the Zustand live store are still **proposed**.

A single-page operations console for the simulated warehouse-1 fleet. It runs on React 19, Vite 8, TypeScript strict, TanStack Query 5 and plain CSS. There is no router and no UI kit. The 3D floor view (added 2026-12-10, the default when WebGL is available) uses three.js 0.187.0, @react-three/fiber 9.8.2 and @react-three/drei 10.7.9, loaded as a separate chunk only when the 3D view is shown.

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

![Dashboard, light theme, 1440 x 900](../../docs/assets/dashboard.png)

### Layout

At 1100 px wide and 700 px tall or more, the dashboard is one screen and the page does not scroll:

```
+-- top bar: brand, site, "Simulated fleet", feed state + snapshot age, sim clock, role, Log out --+
+-- KPI strip: Online | Moving | Charging | In error | Average battery | Lowest battery | Stale ----+
+-- Floor map (2D / 3D), legend on the right -----------+  +-- Robot detail ---------------------+
|  takes the height that is left                         |  +-- Assistant (fills the column) ----+
+-- Fleet table (5 rows) -------------------------------+  |  conversation scrolls inside       |
+-------------------------------------------------------+  +------------------------------------+
  Simulation-only footer
```

- The floor view gets whatever height remains after the KPI strip and the fleet table. The 2D SVG and the 3D canvas share that one box, and the canvas resizes with it.
- Measured with Playwright on 2026-12-10: the last table row ends at 856 px in a 900 px window (1440 x 900), and at 1036 px in a 1080 px window (1920 x 1080). The document never scrolls.
- From 820 px of panel width (a CSS container query), the legend moves beside the view.
- Below these sizes, the page goes back to one scrolling column, and the floor view has a fixed height of `clamp(260px, 56vw, 460px)`.
- The 3D camera frames the floor when the view mounts and on "Reset view". If the window is resized afterwards, it keeps your view, as before.
- Styling is plain CSS with light and dark token pairs (`light-dark()`).
  - Radii follow the hierarchy: 12 px for cards, 8 px for inner surfaces, 6 px for controls.
  - Light mode has one faint shadow. Dark mode relies on borders.
- **One ambient motion.** The dot of a "Moving" status chip pulses. With `prefers-reduced-motion` the pulse is off, and so are the typing dots.

### Panels

- **Login.** `POST /api/v1/auth/login`. The 401 and 429 answers get readable messages.
- **Header.**
  - The role, and the feed state: *Live* (snapshot under 3 s old), *Delayed*, or *Not updating* (the last poll failed). The state is a word, with a coloured dot next to it.
  - How long ago the last snapshot arrived (your clock against your clock), and the simulated clock of the newest robot.
- **KPI strip.** It is computed from the polled snapshot only, by the pure function `computeFleetKpis` in `src/fleet/kpis.ts`. There is no extra request.
  - Online, Moving (`MOVING` or `EXECUTING_MISSION`), Charging, and In error or E-stopped (`ERROR` or `EMERGENCY_STOPPED`). The groups are the legend's.
  - Each count shows "n of N" and one pip per robot (up to 12 robots).
  - Average battery covers the robots that report a value, and says how many do.
  - Lowest battery names the robot. Ties go to the smallest id. A click selects it.
  - Possibly stale counts robots more than 5 s behind the newest one. Robots that never reported are counted apart, as "no data".
  - A non-zero error or stale count, and a lowest battery under 20 %, get a tinted cell with a top rule.
  - The strip re-renders every second, so it has no live region. Screen readers read it on demand.
- **Floor map.** An SVG of the 40 x 25 m floor from [warehouse-1.yaml](../../robotics/python-simulator/scenarios/warehouse-1.yaml). The constants are copied in `src/fleet/mapGeometry.ts`.
  - Map frame REP-103: x east, y north. The y axis is flipped for SVG, and a heading arrow is drawn from `yaw_rad`.
  - Robots are coloured by operational status. A text legend is always shown, plus a dashed outline when a robot is possibly stale.
  - A robot can be selected by click or with Enter or Space.
- **3D floor view.** A "2D map / 3D view" button group (`aria-pressed`) sits next to the panel title. 3D is the default when the browser has WebGL; without it the dashboard opens on the 2D map. See [3D floor view](#3d-floor-view).
- **Fleet table.** Connectivity, status as a tinted chip, battery as a bar, temperature, mission progress, and last seen on the sim clock. The selected row has an accent rule.
- **Robot detail.** The selected robot's full live state, read from the same snapshot. Units are labelled (m, rad, °C, %).
- **Assistant.** `POST /assistant/v1/chat` with the same bearer token. The request and the response are unchanged.
  - **Conversation.** User messages appear as accent bubbles on the right, answers as bubbles on the left with a small robot mark.
    - The history lives in component state for the session only. It is never persisted.
    - The last 10 turns are sent as history.
    - "New conversation" clears it.
  - **Suggested questions.** While the conversation is empty, it offers "Which robot has the lowest battery?", "Which robots are moving?" and "Is any robot in error?". A click sends the question at once.
  - **Waiting.** While an answer is pending, three typing dots and "Reading the fleet data…" are shown, the log is `aria-busy`, and Ask is disabled.
  - **Scrolling.** The conversation scrolls inside the panel and jumps to the latest message.
  - **Composer.**
    - Enter sends and Shift+Enter adds a line. The Enter handler is IME-safe: `isComposing`, plus a 50 ms window after `compositionend` for Safari.
    - The field grows with its text where `field-sizing: content` is supported, between 2 and 6 lines.
    - The character counter appears from 800 characters.
  - **Refusals** have a red-tinted bubble, a red rule and the label "Refused: the assistant cannot control robots". `tools_used` is shown under each answer as "Data used".
  - **Errors** appear in one `role="alert"` line above the composer, and the question goes back into the field:
    - 429: wait, then ask again.
    - 503: the service has no model API key, or the model or the fleet backend is down. The service sends no detail for 5xx answers, so the page names every cause.
    - 502, 504 or a network error: the service cannot be reached.
    - 400 and 422 show the service's detail as text.
  - **Plain text only.** Answers are always rendered as text, never as HTML.
  - **aria-live.** Only the conversation log is `aria-live="polite"`.

![Assistant: an answer from live data, and a refused control request](../../docs/assets/assistant.png)

## 3D floor view

![3D floor view, a robot selected in the scene](../../docs/assets/dashboard-3d.png)

The same data as the 2D map, drawn with react-three-fiber: the 40 x 25 m floor with a 1 m grid (5 m major lines), the two docks, the A-B-C-D loop as dashed floor tape, waypoints A to E, and one stylised robot per known pose. The code is in `src/fleet3d/`.

- **Frame transform.** The API sends REP-103 poses in the `map` frame (x east, y north, yaw counter-clockwise about +z). three.js is y-up, so `sceneGeometry.ts` maps (x, y) to scene (x, 0, -y). That transform is a proper rotation (-90° about +x), so the yaw becomes the same angle about scene +y. The tests check this against three.js itself: yaw 0 faces +x, and yaw +π/2 faces map north, which is scene -z.
- **Same constants as the 2D map.** The floor size, docks, waypoints and the route (`ROUTE_LOOP`) come from `src/fleet/mapGeometry.ts`. The status colours, the legend and the 5 s staleness rule are the 2D map's.
  - The colours are read at runtime from the CSS tokens of `styles.css`, through a probe element, so nothing is copied.
  - They follow the light or dark theme, and `flat` turns off tone mapping, so the colours match the legend.
- **Robots.**
  - A chassis in the status colour, a deck, a lidar puck, wheels, a nose wedge and a heading arrow on the floor. They are built in code, with no downloaded models.
  - They are drawn about 1.3 times the size of a compact AMR so they stay readable. The table has the exact poses.
  - A label (01 to 05) floats above each robot. A robot more than 5 s behind the newest one becomes translucent. A robot with no pose is not drawn, and the legend counts it.
- **Selection.** Clicking a robot selects it, through the same state as the table and the 2D map. The selected robot gets a floor ring and an outlined label.
  - Each robot has one invisible 10-sided cylinder as its click target. Only these cylinders are raycast, so pointer events stay cheap.
  - The labels never take pointer events.
- **Motion.** Each poll gives a new target pose. The robot glides to it with frame-rate-independent exponential smoothing (time constant 0.25 s), so about 98 % of the gap is closed after 1 s.
  - Yaw takes the shortest arc: +179° to -179° turns 2°.
  - A jump of more than 5 m snaps, and so does the first frame.
  - With `prefers-reduced-motion`, every update snaps, and orbit damping is off.
- **Camera.**
  - The opening view shows the whole floor from the south, with north at the top and east to the right, like the 2D map. `frameFloor` computes the closest distance that keeps all four corners in view.
  - OrbitControls: drag to orbit, right-drag to pan, scroll to zoom. The camera cannot go below the floor (polar angle under 90°). Panning stays on the floor plane.
  - "Reset view" goes back to the opening view.
- **Labels.** The labels are plain DOM spans over the canvas, in the main React tree. Each rendered frame moves them to their projected position. drei's `<Html>` was tried first and dropped: it creates one React root per label, and under `StrictMode`'s double mount in dev one label could end up empty.

### Lazy loading

`FloorView` loads `src/fleet3d/Warehouse3D.tsx` with `React.lazy` and `Suspense`. three.js, fiber and drei are only in that chunk. The entry chunk imports nothing from them: the WebGL probe (`webgl.ts`) and the geometry stay three-free. Measured with `vite build` on 2026-12-10, after the visual refresh. Before it, the entry chunk was 283.77 kB (87.79 kB gzip):

| Chunk | Size | gzip |
|---|---|---|
| `index-*.js` (initial) | 290.53 kB | 89.64 kB |
| `index-*.css` | 21.16 kB | 4.95 kB |
| `Warehouse3D-*.js` (on first 3D use) | 947.39 kB | 251.81 kB |

Vite warns that the 3D chunk is over 500 kB. The warning is left on, because that chunk is separate: it is fetched only when the 3D view is shown, and never without WebGL.

### Rendering cost

The canvas uses `frameloop="demand"`. A frame is drawn only when the camera moves, a new pose arrives, or a robot is still gliding toward its pose.

Frames that reach the screen were counted on 2026-12-10, with `gl.clear` calls on the default framebuffer. The run used headless Chromium on SwiftShader (software WebGL, no GPU), with the simulator running in real time, over 5 s per case:

| Case | Frames per second |
|---|---|
| 3D, robots moving, glide on | 16.4 |
| 3D, robots moving, reduced motion | 2 |
| 3D, polls continue but no pose changes (snapshot frozen with `page.route`) | 0 |
| 2D view | 0 |

The frozen case also shows that the dashboard's 1 s clock re-render does not trigger frames.

While robots move, the glide keeps the loop running at whatever rate the machine can draw. That cost buys the smooth motion; on SwiftShader the limit is the software renderer. Reduced motion brings it down to about one frame per poll.

In the same run, the browser console showed:

- one `THREE.Clock` deprecation warning, from inside @react-three/fiber 9.8.2, not from our code;
- SwiftShader's "GPU stall due to ReadPixels" driver message.

### Fallbacks and accessibility

- **Visual only.** The canvas wrapper is `role="img"`. Its label says the 3D view is visual only and points to the fleet table, which stays on screen and is the keyboard path to select a robot.
- **No WebGL.** The view is probed before the chunk is downloaded. Without WebGL, a notice is shown and the 2D map stays usable. An error boundary covers a chunk that fails to load or a context that cannot be created. Fiber's own `fallback` is the last layer.
- **Robot ids are rendered as React text**, never as HTML.

### Limits

- Fixed to warehouse-1, like the 2D map. There are no shelves or walls, because the scenario has none.
- The drawn pose lags the data by about the glide time constant. The table and the detail panel always show the raw values.
- The click target is larger than the robot, so robots closer than about 2 m apart (for example two on one dock) can take each other's clicks. The table is exact.
- No keyboard orbit controls. Use the table, or the 2D map, which is keyboard-selectable.
- Tested in Chromium only: headless with software WebGL, plus a visual check of light and dark.

## Tests

```bash
pnpm --filter @robofleet/frontend test       # Vitest + Testing Library, mocked fetch
```

The unit and component tests cover:

- the map transform (y flip, bounds, heading);
- the 3D geometry (`sceneGeometry.test.ts`):
  - the map-to-scene transform and the yaw sign, checked with three.js;
  - the angle wrap and the glide: frame-rate independence, the shortest arc, the snap on a far jump or with reduced motion, and settling;
  - the camera framing (every corner in view at 4 aspect ratios), the dashed route and the label projection;
- the 2D / 3D toggle in the dashboard, with the 3D chunk and the WebGL probe mocked (jsdom has no WebGL):
  - 3D is the default when WebGL is available;
  - switching to 2D and back to 3D;
  - a robot picked in 3D stays selected in 2D;
  - without WebGL, the dashboard opens on the 2D map; asking for 3D shows the notice and the 2D map stays usable;
- formatting and the relative age;
- the table rendered from a snapshot fixture;
- the response parsers;
- login error handling;
- 401 → back to login;
- the 503 banner;
- the KPI strip: `computeFleetKpis` on the fixture, with ties, no battery data and an empty snapshot (`kpis.test.ts`); the strip in the dashboard (counts, the lowest-battery click that selects the robot, no live region); and the feed state;
- the chat panel:
  - the conversation order and bubbles, and a suggested question that sends itself;
  - the thinking indicator and `aria-busy`, Enter versus Shift+Enter, and "New conversation";
  - the refused style and `tools_used`;
  - 429, 503 (which names the missing key), 502/504 and network errors, and the 422 detail;
  - an answer that contains `<img onerror>`, rendered as text;
  - the history limit.

The Playwright smoke test logs in through the UI, expects 5 robots in the table and on the map, and expects a value to change within 5 s. It needs the full stack and the simulator running, and it reads credentials from the environment only. It is skipped when they are absent:

```bash
pnpm --filter @robofleet/frontend exec playwright install chromium   # once
E2E_EMAIL=observer@robofleet.local E2E_PASSWORD=... pnpm --filter @robofleet/frontend test:e2e
```

A second Playwright test (`e2e/floor-3d.spec.ts`) runs in the light theme at 1440 x 1000:

- It switches to 3D and checks that WebGL drew a real frame (more than 20 distinct colours in the canvas pixels, with the DOM overlays hidden).
- It clicks the robot whose label is farthest from the others, and expects that robot's detail panel and its outlined label.
- It writes `docs/assets/dashboard-3d.png`, overwriting the committed screenshot on every run. Revert the file if you don't want a new picture.
- It emulates reduced motion, so robots snap and the click lands where the label is.

The first switch to 3D after installing the dependencies makes the Vite dev server optimize them and reload the page, which logs you out. Run the test again after that.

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

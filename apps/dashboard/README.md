# @robofleet/frontend

> **Status:** Thin Phase 3 dashboard **implemented** (2026-12-09, in review): login, fleet table, warehouse map, robot detail and the assistant chat panel. It polls the REST API. A lazy-loaded 3D floor view was **implemented** on 2026-12-10 (in review). A visual refresh (one-screen layout, KPI strip, chat redesign) was **implemented** on 2026-12-10; its layout is superseded by the 2026-12-13 redesign below. Views by role (Operations, Maintenance, Diagnostics, Registry) were **implemented** on 2026-12-10 (in review). They were display only, except the admin registration form, until the robot controls below. A colourful redesign (hero card, pastel tiles, alerts card, session battery chart, filterable fleet table) was **implemented** on 2026-12-13 (in review). The chat panel is coded against the AI assistant's contract, served since 2026-12-14 by the Strands fleet agent (`apps/ai-agent/src/robofleet_fleet_agent/api/contract/chat_schemas.py`: same route, port and fields; the earlier LangChain assistant was removed). Its unit tests use a mocked API; it was run against the fleet agent on 2026-12-13 for the current screenshot. The maintenance proposal card of [ADR-0020](../../docs/architecture/adr/0020-maintenance-proposals-human-approval.md) (step B, approve or reject a proposed work order) was **implemented** on 2026-12-15 against a mocked API only: it has **not been run** against the live fleet agent, and ADR-0020 is still Proposed. The robot controls of the Operations view (missions and emergency stop, [ADR-0026](../../docs/architecture/adr/0026-robot-command-channel.md)) and the larger maps were **implemented** on 2026-12-28, and run against the live stack the same day. The WebSocket gateway of [ADR-0010](../../docs/architecture/adr/0010-realtime-websocket-fanout.md) and the Zustand live store are still **proposed**. Manual driving ([ADR-0027](../../docs/architecture/adr/0027-manual-driving.md)) was **implemented** on 2026-12-29, tested with a mocked API and checked on the running stack. The 3D view of Operations, with its follow camera, was **implemented** on 2026-12-29 (in review) and measured on the running stack.

A single-page operations console for the simulated warehouse-1 fleet. It runs on React 19, Vite 8, TypeScript strict, TanStack Query 5 and plain CSS. There is no router and no UI kit. The 3D floor view (added 2026-12-10, the default when WebGL is available) uses three.js 0.188.0, @react-three/fiber 9.8.2 and @react-three/drei 10.7.9, loaded as a separate chunk only when the 3D view is shown.

## Run

The dashboard needs the stack running: `pnpm infra:up`, then the backend on 127.0.0.1:3000 (migrated and seeded, see [apps/backend](../backend/README.md)) and the telemetry worker. The simulator publishes the moving robots:

```bash
uv run --env-file .env robofleet-telemetry-worker
uv run --env-file .env robofleet-sim apps/simulator/scenarios/warehouse-1.yaml --sink kafka --duration-s 600 --real-time-factor 1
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


### Container image (Kubernetes step K1, ADR-0021)

```bash
docker build -f apps/dashboard/Dockerfile -t robofleet/frontend:dev .   # from the repository root
docker run --rm -p 127.0.0.1:8080:8080 robofleet/frontend:dev
```

The Vite build is served by nginx's unprivileged image (uid 101) on port 8080 ([`nginx/default.conf`](nginx/default.conf)). Any unknown path falls back to `index.html` (single-page app), `/assets/` files are cached for a year, and `index.html` is never cached. nginx does not proxy `/api` or `/assistant`: in the cluster the Gateway routes them (step K5), so on its own the image shows the login page only.

### Ports and proxy

The browser only talks to the Vite server. Vite proxies two prefixes, so every call is same-origin and the backend needs no CORS configuration:

| Prefix | Target | Service |
|---|---|---|
| `/api` | `http://127.0.0.1:3000` | NestJS backend (`apps/backend`) |
| `/assistant` | `http://127.0.0.1:8100` | AI assistant, the Strands fleet agent (`apps/ai-agent`). The path is forwarded unchanged: `/assistant/v1/chat` and `/assistant/v1/chat/stream` (SSE, not buffered) |

The proxy exists only in `vite dev`. A production deployment needs a reverse proxy with the same two routes (Phase 8).

## What it shows

![Dashboard, light theme, 1440 x 900](../../docs/assets/dashboard.png)

### Layout

The overview scrolls. At 1100 px wide or more it has a full-width summary row, then a main column and a side column of the same widths:

```
+-- top bar: brand + site + "Simulated fleet" | centred view pills | freshness, sim clock, avatar + role, Log out --+
+-- Hero card (deep blue): title, Online / Average battery / Moving, AMR drawing --+  +-- 2 x 2 tiles -----------+
+-- Floor map (2D / 3D), legend below ----------------------------------------------+  +-- Important alerts ------+
+-- Fleet table, filter pills All / Moving / Charging / Attention ----------------+  +-- Average battery chart -+
+-- Robot detail ------------------------------------------------------------------+  +-- Assistant ------------+
  Simulation-only footer
```

- The floor view has a fixed height, `clamp(440px, 100vh - 300px, 820px)` (since 2026-12-28; before: 340 to 560 px). The 2D SVG and the 3D canvas share that box, and the canvas resizes with it. It fits in the window once scrolled to, but not on the first screen with the summary row: the 3D e2e test scrolls to it before it clicks a robot.
- Because the page scrolls now, the mouse wheel over the 3D canvas zooms the camera instead of scrolling the page. Scroll beside the canvas, or use the 2D map.
- The legend is under the view, so that the floor gets the whole width.
- Under 1280 px the view pills move to their own row. Under 1100 px the page is one column and the tiles go 4 across. Under 760 px the hero drops its drawing and stacks its numbers.
- The 3D camera frames the floor when the view mounts and on "Reset view". If the window is resized afterwards, it keeps your view, as before.

### Design

The redesign of 2026-12-13 follows a reference the owner liked: colourful but calm. The app stays a dense operations console.

- **Page and frame.** A soft blue to lavender to warm-grey gradient. The console sits in one frosted frame (`backdrop-filter`, a translucent fill where it is not supported).
- **Cards.** White cards with one soft shadow. Radii follow the hierarchy: 28 px frame, 22 px cards, 14 px inner surfaces, round pills.
- **One strong element.** The hero card is the only deep blue surface: a navy to bright-blue gradient, a faint star field, and an original inline SVG drawing of a warehouse AMR carrying a tote (`src/ui/AmrIllustration.tsx`, `aria-hidden`, no image file). White text sits on the two darker stops (9.5:1 or more).
- **Four pastel tints** give cards and tiles their identity: lavender, mint, butter and sky. Each has a deeper shade for icon squares and an ink colour. Every text pair was checked with a WCAG contrast script, in light and dark: 4.8:1 or more.
  - Alerts card: butter.
  - Assistant: lavender header.
  - Maintenance: the watchlist is butter, the battery bars sky, and the charging list mint.
  - Diagnostics: the robot picker is sky.
  - Registry: the form is mint.
  - Plain-text notes: lavender.
- **Status colours** stay reserved for status, always next to a word. In the table the status is coloured text with a dot.
- **Icons** are inline SVG line icons drawn for the app (`src/ui/icons.tsx`), all decorative and next to a label. There is no icon library, no chart library and no web font: the system stack (Segoe UI Variable on Windows) is used.
- **Dark theme.** A deep-navy variant of the same tokens (`light-dark()`), with the tints darkened and their inks lightened.
- **Motion.** The only ambient motion is the pulsing dot of a "Moving" status. It animates only `transform` and `opacity`: with a shadow, it repainted the page at every frame. Nothing in the chart animates. With `prefers-reduced-motion` the pulse is off, and so are the typing dots.

### Panels

- **Login.** `POST /api/v1/auth/login`. The 401 and 429 answers get readable messages.
- **Header.**
  - The role, and the feed state: *Live* (snapshot under 3 s old), *Delayed*, *No telemetry* (the backend answers, but robots that reported before are all Stale or Offline), or *Not updating* (the last poll failed). The state is a word, with a coloured dot next to it.
  - With *No telemetry*, a warning banner on every tab says "No robot is sending data. Positions and statuses may be out of date." It is announced once, not at every poll. It is not shown when no robot has ever reported, and it gives way to the error banner. No control is disabled, the emergency stop included.
  - How long ago the last snapshot arrived (your clock against your clock), and the simulated clock of the newest robot.
- **Fleet summary** (region "Fleet summary"). It is computed from the polled snapshot only, by the pure function `computeFleetKpis` in `src/overview/kpis.ts`. There is no extra request.
  - **Hero card**: Online, Average battery and Moving (`MOVING` or `EXECUTING_MISSION`), each as "n of N". Average battery covers the robots that report a value, and says how many do.
  - **Tiles**: Charging (mint), In error or E-stopped (lavender; `ERROR` or `EMERGENCY_STOPPED`), Possibly stale (butter; more than 5 s behind the newest robot, robots that never reported are counted apart as "no data"), and Lowest battery (sky; it names the robot, ties go to the smallest id, and a click selects it).
  - A non-zero error or stale count, and a lowest battery under 20 %, get a ring in the status tone.
  - **Deltas are real or absent.** A badge such as "+1 since login" appears only when the value differs from the first snapshot of the session (`sessionDelta` in `src/overview/history.ts`, rounded to whole robots or battery points). A constant fleet shows no badge.
  - The summary re-renders every second, so it has no live region. Screen readers read it on demand.
- **Important alerts** (butter card). The top 4 robots of the maintenance watchlist (`computeWatchlist`), worst first. Each row shows the robot id, its worst reason in words, how many more reasons it has, and a severity dot (red cross for critical, yellow exclamation mark for a warning, with the word for screen readers). With nothing to report it says "All robots operating normally". "Details" opens the Maintenance view and moves the focus to its tab. It is shown only to roles that have that view. These are display thresholds checked in the browser, not safety limits, and the card says so.
- **Average battery chart.** The fleet average battery since you logged in, one point per successful poll. It is plain SVG with a smooth teal area line. The curve is monotone cubic (`monotonePath` in `src/overview/chartGeometry.ts`), so it never overshoots the data.
  - **Memory.** The samples live in a bounded in-memory ring buffer: 10 minutes and at most 720 samples (`appendSample`). It is lost on logout or reload.
  - **Range.** Pills for 1, 5 and 10 minutes (1 min by default). The y axis fits the data, padded to at least 4 points, inside 0 to 100 %.
  - **Gaps.** A gap of more than 5 s (a background tab, failed polls) is drawn as a gap.
  - **Reading values.** Hovering shows the value and its age. The current value and the range's low and high are plain text above the plot, so the plot itself is `aria-hidden`.
  - **Before data.** It needs two polls before drawing.
- **Floor map.** An SVG of the 40 x 25 m floor from [warehouse-1.yaml](../simulator/scenarios/warehouse-1.yaml). The constants are copied in `src/floorMap/mapGeometry.ts`.
  - Map frame REP-103: x east, y north. The y axis is flipped for SVG, and a heading arrow is drawn from `yaw_rad`.
  - Robots are coloured by operational status. A text legend is always shown, plus a dashed outline when a robot is possibly stale.
  - The marker shows a short name, R1 to R5. The full id is in its accessible name. The selected robot has a dark ring.
  - A robot can be selected by click or with Enter or Space.
- **3D floor view.** A "2D map / 3D view" button group (`aria-pressed`) sits next to the panel title. 3D is the default when the browser has WebGL; without it the dashboard opens on the 2D map. See [3D floor view](#3d-floor-view).
- **Fleet table.** Connectivity, status as coloured text with a dot, and battery as a ring gauge next to the number: green from 50 %, amber under 50 %, red under 20 %. Then temperature, mission progress, and last seen on the sim clock. The selected row has an accent rule.
  - **Filter pills.** All, Moving, Charging and Attention, each with its count (`filterFleet` in `src/overview/fleetFilter.ts`). They filter on the client only. Attention is exactly the maintenance watchlist.
  - **Details.** Each row has a "Details" button (named "Details of rbt-…"). For a role with Diagnostics it selects the robot, opens Diagnostics and focuses its tab. Otherwise it selects the robot, and the robot detail card below the table shows it.
- **Robot detail.** The selected robot's full live state, read from the same snapshot. Units are labelled (m, rad, °C, %).
- **Assistant.** `POST /assistant/v1/chat/stream` (SSE, ADR-0023) with the same bearer token and body as `POST /assistant/v1/chat`.
  - **Live progress.** While the agent works, the pending bubble shows one line built from its tool events ("Checking the fleet…", "Reading maintenance history…", "Working…" for an unknown tool; fixed labels, never a raw tool name). It is also announced in a polite live region. The final answer replaces it.
  - **Errors.** A 401, before or during the stream, ends the session. A 503 or 504 shows the error with "Try again". A stream that ends without its `final` event is shown as unreachable and is never re-asked.
  - **Fallback.** Only a 404 from the stream route (an older agent) falls back to `POST /assistant/v1/chat`, with a console warning; any other failure is never retried automatically, so a question never runs twice.
  - Code: `src/assistant/` (`useAssistantChat.ts` the flow, `chatStream.ts` the stream client, `sse.ts` the parser, `toolProgress.ts` the labels, `chatErrors.ts` the messages).
  - **Conversation.** User messages appear as blue gradient bubbles on the right, answers as white bubbles on the left with a small robot mark, under a lavender header. Refusals keep their own red style.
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
  - **Maintenance proposals** ([ADR-0020](../../docs/architecture/adr/0020-maintenance-proposals-human-approval.md); mocked API only, not yet run live). The assistant may propose a maintenance work order; nothing is written until a person approves it, and a work order never commands a robot.
    - **The card.** When a chat answer (200) or a refused question (409 problem) carries `needs_approval`, a butter-tinted "Maintenance proposal" card appears at the end of the conversation (`src/assistant/ProposalCard.tsx`). It shows the robot, the priority as a badge with its word (low: grey, medium: amber, high: red) and the summary, and says that nothing is created until it is approved. The summary is model text: it is rendered as plain text, never as HTML or markdown. The proposal is kept apart from the turns, so it is never sent back as history.
    - **Buttons.** "Approve" is shown only to `MAINTENANCE_ENGINEER` and `ADMIN` (the role from the login answer). This is cosmetic: the fleet agent asks the backend for the role on every approval. Every role sees "Reject", and the other roles read that only an engineer or an admin can approve. Both buttons, Ask and "New conversation" are disabled while a decision is in flight ("Sending your approval…").
    - **Decision.** `POST /assistant/v1/chat/approve` with exactly `{interrupt_id, decision}` (the service refuses any other field). The log then shows the decision as a user turn ("Approved the maintenance proposal for rbt-…"), then the reply. The reply starts with a fixed status line built from the server's `decision_outcome`, never from the model's text: "Work order created for rbt-…" (green), "Proposal for rbt-… rejected, nothing created." (grey) or "Approved, but the work order for rbt-… could not be saved. Nothing was created." (amber). If the field is missing, an amber line says the server did not report the outcome. A reply that carries a new `needs_approval` shows a new card.
    - **Pending.** While a proposal is pending, the server answers 409 to any new question, with the proposal: the card comes back, the alert asks the user to approve or reject first, and the question goes back into the field. "New conversation" clears the turns but keeps the card, since the server still holds the proposal.
    - **Errors.** 403 on approve: the account may not approve, and the card stays so the user can reject. 404: the proposal is no longer pending (already decided or expired), and the card is removed. 409: decide first. 400 or 422: the decision was refused, reload and try again. 429, 503, 502/504 and network errors use the chat messages.
  - **aria-live.** Only the conversation log is `aria-live="polite"`.

![Assistant: an answer from live data, and a refused control request](../../docs/assets/assistant.png)

## Views by role

The top bar has the view tabs, as centred pills. Each role sees only its own tabs and lands on its home tab after login. A tab a role may not use is not rendered at all. The mapping is in `src/app/views.ts`:

| Role | Tabs | Home tab |
|---|---|---|
| `ADMIN` | Overview, Operations, Maintenance, Diagnostics, Registry | Overview |
| `FLEET_OPERATOR` | Overview, Operations | Operations |
| `MAINTENANCE_ENGINEER` | Overview, Maintenance | Maintenance |
| `ROBOTICS_ENGINEER` | Overview, Diagnostics | Diagnostics |
| `OBSERVER` | Overview (no tab row, labelled "Read-only access") | Overview |
| Any other value | Overview only (least privilege) | Overview |

**This is presentation, not security.** The backend's RBAC (`@Roles` on every route) is the real enforcement. Hiding the Registry tab from a non-admin is a convenience: `POST /api/v1/robots` still answers 403 to every role but `ADMIN`, and the form handles that answer too.

The robot controls (missions, manual driving, emergency stop) are in the Operations view only, and only for `ADMIN` and `FLEET_OPERATOR` (`canCommandRobots`). The other writes in the UI are the admin's robot registration and the decision on a maintenance proposal.

- **Tabs.** WAI-ARIA tabs with automatic activation (`src/app/ViewTabs.tsx`): `role="tablist"`, `tab` and `tabpanel`, `aria-selected`, and a roving tabindex. Left and Right move and select, Home and End go to the first and last tab.
  - The tab is React state only. It is not mirrored in the URL: the token is in memory, so a reload logs out anyway.
  - The live snapshot is polled once, by the shell, and shared by every view. The selected robot is shared too, so a robot picked in the overview is the one Diagnostics opens on.
  - The Overview stays mounted (hidden) while another tab is shown, so the assistant conversation, the 2D/3D choice and the session history survive a tab switch. Hidden, it takes one history sample per poll and renders nothing else. Its floor view is unmounted, so a hidden 3D canvas does not keep drawing.
- **Overview** (all roles). The dashboard described above. The tabs are centred pills in the top bar. The observer has no tab row and sees a "Read-only access" tag there instead.
- **Operations** (fleet operator). A large floor map (2D by default, 3D with the "3D view" button), the controls of the selected robot beside it, and the robots table under it: robots on a mission first, then moving, then the rest (`operationsOrder` in `src/operations/operations.ts`). Under 1100 px everything is in one column. The robot panel is sticky, so the emergency stop stays on screen while the page scrolls.

  | Drawn floor (px) | 1366 x 768 | 1920 x 1080 |
  |---|---|---|
  | Operations, before | 355 x 222 | 355 x 222 |
  | Operations, now | 777 x 486 | 1226 x 766 |
  | Overview 2D, before | 486 x 304 | 803 x 502 |
  | Overview 2D, now | 673 x 421 | 1122 x 701 |

  - **Send to a point.** With a robot selected, "Send to a point" starts the choose mode. A click on the floor, a button A to E, or the x and y fields give the target, in metres in the `map` frame. A click within 0.8 m of a named point means that point.
    - The two fields hold the target, rounded to 0.1 m: the Send button shows exactly what is sent. A click on the map never sends anything.
    - Escape, Cancel, or selecting another robot leaves the mode.
    - The page coordinates go through `screenToSvg` and `svgToWorld` (`src/floorMap/mapGeometry.ts`). A click outside the floor is ignored, not moved to the wall.
    - **In 3D** the floor is not clickable. The hint says so, and the buttons A to E and the x and y fields still work.
  - **3D view, with a follow camera.** The same scene as the Overview's, at the size of the 2D map. See [Driving in 3D](#driving-in-3d).
  - **Follow.** The mission comes from `GET /api/v1/missions` (every second while a mission is active, every 5 s otherwise, and after each action). The progress comes from the live state, and only when both name the same mission. ASSIGNED reads "Waiting for the robot to confirm". The map shows the target and a line from the robot. "Last missions" lists the newest 8, with the reason of a failure in plain words. These times are the backend's clock in your local time, not the simulated clock.
  - **Emergency stop.** One click, no confirmation, never disabled: every press sends a request at once, even while another request or an earlier stop still waits.
    - The panel shows what the API answered: "Robot 1 confirmed the stop at …" (200 only), "Not confirmed: it may still be moving" (504, no answer after 5 s, or any answer in doubt), or "Not connected: nothing was sent" (503 with the backend's explanation). The last two are alerts that name their robot, and stay until dismissed, on every tab.
    - The robot's status comes only from the live state. A press never shows a robot as stopped.
    - TanStack Query pauses a mutation while the browser is offline and sends it later. That is turned off here (`networkMode: 'always'`): a late stop, or a late reset, would be a surprise.
    - The reset asks for a confirmation in the page, because the robot then goes back to its patrol and moves at once. It is not a modal dialog, which would block the stop button.
  - **Drive by hand** ([ADR-0027](../../docs/architecture/adr/0027-manual-driving.md)). "Take control" in the *Drive Robot N* panel, right under the emergency stop. Both fit on one screen at 1366 x 768.
    - **Hold to move.** Four hold buttons (mouse, touch, Space or Enter) or the arrow keys, at 0.6 m/s and 1.0 rad/s (`src/control/heldMotion.ts`). Forward and a turn go together, opposite directions cancel out. Everything held is let go on key or pointer up, when the focus leaves the drive controls, when the window loses the focus or is hidden, and when a context menu opens (the browser's menu can swallow the key up). It then takes a new press.
    - **The arrow keys drive only while the focus is in the drive controls**, which get it when control is taken, unless the operator is already on another control. The panel says when they do not have it. Ctrl, Alt and Cmd shortcuts never drive, and stop what is held.
    - **The orders** (`src/control/driveLoop.ts`) leave every 100 ms, also at speed 0, and at once when the motion changes. At most 2 wait for an answer, because a browser opens about 6 connections to one host over HTTP/1.1, and the emergency stop needs one. An order is aborted after 500 ms, and as soon as the motion ends.
    - **The map** draws the driven robot from the answers, 10 times per second. The other robots, and this one when an answer has no position, come from the poll.
    - **One answer renders only what it changes** (`src/control/drivingReport.ts`): the marker of the driven robot, the state and the speed. The report is not React state of the view. When it was, the whole view rendered 10 times per second, and the orders left so late that the robot halted while a key was held.
    - **The state is the robot's own report.** "Standing still" needs a reported speed of 0 and a `last_sequence` after the last order to move. Without a new report for 1 s the panel says "The robot reports nothing", and without a confirmed order for 1 s "No order confirmed".
    - **The end.** After 5 s without a confirmed order, or after a 400, 403, 404, 409 or unreadable answer, the page stops driving and says why. It never takes control again by itself. A 429, a 503 or a network error does not end it: the order is only not confirmed, and the final text shows the API's last explanation. These texts tell what happened, never what the robot does now.
    - **An emergency stop** of the driven robot first ends the driving in the page, then is sent as always.
    - **Leaving** (another robot, another tab, logout) stops the orders, and does not release the robot. It stops by itself after 0.3 s and waits there, instead of going back on patrol because someone changed tab.
  - Code: `src/control/` (stop, reset, manual driving), `src/missions/` (missions), `src/api/missions.ts`, `src/api/manualControl.ts`.

  ![Operations view](../../docs/assets/view-operations.png)

- **Maintenance** (maintenance engineer). A health watchlist, worst first, with each reason in words (`computeWatchlist` in `src/fleet/health.ts`, a pure function). Next to it: battery by robot, lowest first, with ticks at both thresholds, and the robots that are charging.
  - The thresholds are named constants. They are **display thresholds for the simulated fleet**, not robot limits or safety limits.

    | Rule | Critical | Warning |
    |---|---|---|
    | Battery | under 15 % and not charging | under 30 % and not charging, or under 15 % while charging |
    | Temperature | 60 °C or more | 45 °C or more |
    | Status | Error, E-stopped | Maintenance |
    | Data | connectivity Offline | connectivity Stale or Unknown (never reported), or more than 5 s behind the newest robot |

  - A charging robot counts one level lower: charging is the fix for a low battery.
  - Robots are sorted critical first, then by number of reasons, then by id.
  - The overview's table and fleet summary keep their own low-battery hint, 20 %. That is a known difference.

  ![Maintenance view](../../docs/assets/view-maintenance.png)

- **Diagnostics** (robotics engineer). Pick a robot in the list. The view then shows three things:
  - **Telemetry**, from `GET /api/v1/robots/{id}/live`, polled every second while the tab is shown. It covers the pose (x and y in metres, yaw in radians and degrees, REP-103 `map` frame), connectivity, status, last seen on the sim clock and the lag behind the newest robot of the shared snapshot, battery and temperature.
  - **The registry record**, from `GET /api/v1/robots/{id}`.
  - **The raw live JSON**, exactly as the API sent it.

  Robot payloads are untrusted, so the raw JSON is React text inside a `<pre>`, never HTML. Robot ids come from the snapshot and are checked against `^rbt-[a-z0-9-]{1,40}$` before they go into a path.

  ![Diagnostics view](../../docs/assets/view-diagnostics.png)

- **Registry** (admin). The robot registry from `GET /api/v1/robots`, 50 per page, with **Load more** while `next_cursor` is set. Beside it, the **Register a robot** form for `POST /api/v1/robots`.
  - **Fields.** The form mirrors `RegisterRobotDto` (`apps/backend/src/modules/fleet/adapters/http/robot.dto.ts`): serial number, model, site id, capabilities (checkboxes), and the firmware and software versions.
    - The patterns and the capability list are copied in `src/api/robots.ts`.
    - Empty versions are left out of the request, because the DTO rejects `""` and `null`. Capabilities may be empty.
    - The derived robot id (`rbt-` plus the lowercase serial) is shown as you type.
  - **Outcomes.** Each answer has its own message, in a result box that gets the focus:

    | Answer | Message |
    |---|---|
    | 201 | Registered. The form is cleared. |
    | 200 | Already registered with the same data, nothing changed. |
    | 409 | Conflict. The differing fields from the problem details are listed. |
    | 403 | Your role cannot register robots. |
    | 400 | The problem's field errors go on their fields; others are listed. |

    After a 201 or a 200, the registry queries are invalidated, so the list refreshes.
  - **Errors.** Client-side errors are linked to their field with `aria-describedby` and `aria-invalid`, and the first invalid field gets the focus.
  - A newly registered robot has no live state until it sends telemetry. The overview then lists it as Unknown.

  ![Registry view](../../docs/assets/view-registry.png)

## 3D floor view

![3D floor view, a robot selected in the scene](../../docs/assets/dashboard-3d.png)

This screenshot still shows the code-built robots, without the warehouse scenery. `e2e/floor-3d.spec.ts` will replace it the next time it runs against the stack.

The same data as the 2D map, drawn with react-three-fiber: the 40 x 25 m floor with a 1 m grid (5 m major lines), the two docks, the A-B-C-D loop as dashed floor tape, waypoints A to E, and one robot per known pose, drawn with a CC0 glTF model (2026-12-14, in review). Around them is a decorative warehouse: walls, loading doors, pallet racking, shelving and props (2026-12-15, in review, see [Warehouse scenery](#warehouse-scenery)). The code is in `src/fleet3d/`.

- **Frame transform.** The API sends REP-103 poses in the `map` frame (x east, y north, yaw counter-clockwise about +z). three.js is y-up, so `sceneGeometry.ts` maps (x, y) to scene (x, 0, -y). That transform is a proper rotation (-90° about +x), so the yaw becomes the same angle about scene +y. The tests check this against three.js itself: yaw 0 faces +x, and yaw +π/2 faces map north, which is scene -z.
- **Same constants as the 2D map.** The floor size, docks, waypoints and the route (`ROUTE_LOOP`) come from `src/floorMap/mapGeometry.ts`. The status colours, the legend and the 5 s staleness rule are the 2D map's.
  - The colours are read at runtime from the CSS tokens of `styles.css`, through a probe element, so nothing is copied.
  - They follow the light or dark theme, and `flat` turns off tone mapping, so the colours match the legend.
- **Robots.**
  - Each robot is a glTF model: "Rover" by Quaternius, CC0 1.0, from [Poly Pizza](https://poly.pizza/m/tzOLXetacM). The file is `public/models/amr-rover.glb` (331 KB, 5,242 triangles, unmodified). Source, licence, date and SHA-256 are in [`public/models/LICENSE.md`](public/models/LICENSE.md). It is a stylised wheeled rover, not a real vendor's robot.
  - Under each robot, a disc in the status colour and a heading arrow on the floor carry the status. The model keeps its own colours. The disc, the arrow and the selection ring sit just above the dock tops (0.03 m), so a robot on a dock or a waypoint keeps them visible.
  - `RobotModel.tsx` loads the file once with drei's `useGLTF`, with Draco and meshopt off so no decoder is fetched from a CDN. The download is preloaded when the 3D chunk loads. Each robot draws a `scene.clone()`, so the 5 robots share one set of geometry, texture and materials. A stale robot gets translucent twins of those materials, built once.
  - **Scale.** `robotModelFit.ts` reads the model's bounds once and scales it uniformly to 1.3 m along the heading, wheels included. That is close to the code-built robot (a 1.15 m chassis, 1.44 m to the nose tip). The width (about 1.15 m) and the height (about 1.2 m) follow from the model's own proportions. The footprint is centred, and the wheels rest on the floor. Robots are drawn about 1.3 times the size of a compact AMR so they stay readable. The table has the exact poses.
  - **Heading.** The model's front (windshield and headlights) is its +z axis. A +π/2 turn about scene +y puts it on the robot's local +x, which is the REP-103 heading once the yaw is applied. A unit test checks the turn with three.js. Renders with mocked poses at yaw 0, π and -π/2 showed the windshield on the side of the floor arrow. At yaw π/2 (driving away from the camera), the rear faced the camera. The windshield is the large dark pane; in the source preview it is on the same face as the amber headlights.
  - **Fallback.** While the model loads, or if it fails (404, network error, corrupt file), each robot is drawn with the code-built body. That body is a chassis in the status colour, a deck, a lidar puck, wheels and a nose wedge. The label, the click target, the selection ring and the glide sit outside that error boundary, so selection keeps working. A failure logs one console warning and is not retried before the next page load.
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

### Driving in 3D

Only in the Operations view (2026-12-29). The Overview has none of this.

- **The driven robot moves from its own reports**, 10 per second, like on the 2D map. `Robot3D.tsx` subscribes to the report store and asks for a frame, without any React render. The robot is drawn at a steady speed toward the last report over 150 ms (`reportGlide.ts`). When the driving ends, it glides back to the polled pose.
- **"Follow Robot N"** (`followCamera.ts` for the geometry, `SceneCamera.tsx` for the scene). The camera sits 7 m behind the robot and 3.6 m high, and looks 5 m ahead of it: forward is up, left is left.
  - It turns on when control is taken in 3D. The operator can turn it off, and "Reset view" or another selected robot turns it off too. The view then stays where it is.
  - The orbit controls are off while it follows.
  - It never goes through a wall. A wall, a rack or a shelf behind the robot brings the camera closer and higher, up to right above the robot, at 4.4 m. The operator then sees only about 3 m ahead.
  - The turns are smoothed (0.15 s), the distance too (0.3 s). The position of the robot is not smoothed again.
  - With `prefers-reduced-motion` the camera moves and never turns: 10 m above the floor, north at the top. That is higher than the walls and the roof trusses, because from 4.4 m the operator would see about 1 m on one side of the robot.
- **Active missions** are drawn flat on the floor: a ring and a dot at the target, and a line from the robot. The point that is chosen and not sent yet says so.
- **Another robot can be clicked by mistake.** Like on the 2D map, a click on another robot selects it, and that ends the driving: the robot stops by itself.
- **Safety.** Nothing in the scene sends an order. A press on the canvas, or on the Follow and 2D/3D buttons, takes the focus out of the drive controls, so the robot stops. If the 3D code cannot be downloaded or the browser takes the graphics context back, a notice appears with the 2D map, and the driving and the emergency stop go on.

### Warehouse scenery

**Decoration only.** The simulator has no obstacles: robots do not see, avoid or bump into any of this. The scenery makes the view read as a warehouse. The legend says so too.

- **What is drawn.**
  - A concrete floor: a generated mottling texture, multiplied with the theme's floor colour.
  - Yellow lane lines along the storage aisles.
  - Hatched zones: around the docks, and in front of the two loading doors.
  - Chargers on the west wall, behind the docks.
  - Tall north and east walls. The north wall has two loading doors: Kenney door frames with roller shutters.
  - Low south and west walls, so the opening camera never looks through a tall wall.
  - Pallet racking with pallets and cartons. Light shelving with cartons. Stacked pallets, carton stacks and cones.
  - Roof trusses along the tall walls and across the east storage, with pendant lamps under them.
- **Placement from the scenario, not guessed.** `warehouseLayout.ts` copies each robot's start, route and dock from `warehouse-1.yaml`. A test checks that copy against the file.
  - It computes where a robot can be: every drive (start to route[0], then around the loop), every straight dock return from any point of those drives (the triangles dock-P-Q), every drive back from the dock to a waypoint, the docks and the waypoints.
  - Every solid item, lane line, loading zone and lamp keeps **1.5 m** from that area. That is the drawn robot's half-diagonal (about 0.87 m) plus the 0.8 m a corner can bulge at 1.2 m/s and 1.5 rad/s, rounded up.
  - So the scenery sits in the free strips the scenario leaves: east of x = 31.5 m, north of y = 21.5 m (except near robot 5's start), and a wedge in the west, stepped back from the docks-to-D diagonal.
  - The chargers and the dock hatch are the only items that touch a dock, on purpose.
- **Models.** Eight CC0 glTF files: pallet, carton, carton stack, shelving unit, pendant lamp and roof truss by Quaternius, a door frame by Kenney, and a traffic cone by Quaternius. Together they weigh 135 KB. Sources, dates and SHA-256 are in [`public/models/LICENSE.md`](public/models/LICENSE.md).
  - The pallet racking, walls, shutters, markings and chargers are built in code, because no CC0 racking or shutter model was found.
  - Each model is loaded once and drawn as one `InstancedMesh` per material, whatever the copy count. Repeated boxes (uprights, beams, walls, lanes) are instanced too.
  - Each model has its own error boundary. A missing file removes only that prop; robots and selection are not affected.
- **Walls you can see through from outside.** The tall walls are one-sided planes that face the hall. Orbit behind one and it disappears (back-face culling), like a cut-away model, so it never hides the robots.
- **Look.**
  - Hemisphere light (cool sky, warm bounce) plus one warm key light with shadows. Shadows are cast only by robots, rack uprights, cartons, shelving and chargers.
  - A light fog from 55 m to 170 m from the camera, so only the far end of the hall fades.
  - Light and dark themes have their own wall colours and light levels. The racking, pallets and cartons keep their real colours.
- **Cost, measured on 2026-12-15.**
  - Method: headless Chromium on SwiftShader (software WebGL), mocked API, 5 robots. WebGL draw calls were counted per frame, all passes including the shadow map, at the opening view after "Reset view".
  - Before the scenery (glTF robots only): 70 draw calls and 74,275 triangles per frame.
  - With the scenery: 108 draw calls and 146,561 triangles per frame.
  - `frameloop="demand"` is unchanged, so a still scene draws nothing.

### Lazy loading

`FloorView` loads `src/fleet3d/Warehouse3D.tsx` with `React.lazy` and `Suspense`. three.js, fiber and drei are only in that chunk. The entry chunk imports nothing from them: the WebGL probe (`webgl.ts`) and the geometry stay three-free. Measured with `vite build` on 2026-12-29, with the driving panel and the 3D view of Operations. On 2026-12-13, after the colourful redesign, the entry chunk was 346.79 kB (104.22 kB gzip) and the CSS 37.93 kB (8.26 kB gzip); before the redesign, 328.40 kB (98.32 kB gzip) and 27.21 kB (6.07 kB gzip). The 3D chunk was re-measured on 2026-12-14, after the glTF robots were added: it grew from 947.39 kB (251.81 kB gzip) because of the glTF loader. On 2026-12-15 the warehouse scenery added 11.2 kB more (1,022.59 kB to 1,033.80 kB). The entry chunk did not change with the scenery. Today:

| Chunk | Size | gzip |
|---|---|---|
| `index-*.js` (initial) | 384.17 kB | 116.59 kB |
| `index-*.css` | 45.31 kB | 9.53 kB |
| `Warehouse3D-*.js` (on first 3D use) | 1,038.19 kB | 279.59 kB |
| `models/*.glb` (fetched with the 3D chunk: the robot, then 8 scenery models) | 466.49 kB (331.29 + 135.20) | not compressed by Vite |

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

**While driving**, measured on 2026-12-29 on the development laptop: Edge headless, Intel UHD Graphics (Direct3D 11), 1440 x 900, the real stack, the Vite dev server. Each run holds forward and left for 12 s in Operations. An order should leave every 100 ms, and the robot halts after 300 ms without one.

| Case | Runs | Gap between orders, p95 | Longest gap | Gaps over 250 ms | Frames per second | Main thread busy |
|---|---|---|---|---|---|---|
| 2D, before the 3D view was added | 2 | 247 and 266 ms | 373 and 455 ms | 5 and 6 | - | 63 % (one run) |
| 2D | 2 | 102 to 113 ms | 162 ms | 0 | - | 15 to 20 % |
| 3D, follow off | 2 | 129 to 134 ms | 203 ms | 0 | 56 to 57 | 42 to 45 % |
| 3D, follow on | 4 | 141 to 171 ms | 233 ms | 0 | 56 to 57 | 49 to 53 % |

Two more runs did not drive: the robot was charging or returning to its dock, and refused. Three later follow runs, on a more loaded laptop, had a p95 of 141 to 163 ms and 54 to 55 frames per second; one of them had one gap of 501 ms. These are small samples on one machine, not a guarantee. Three causes of regular stalls were removed: the pulsing dot repainted the page at every frame, the clock of the header rendered the whole page every second, and the hidden Overview rendered at every poll. **A loaded laptop can still stall long enough to halt the robot.** It happened once in another check, on a moment when the page itself took 36 s to open, and one of the runs above had an unexplained stall of 0.7 s before the driving.

In the run of 2026-12-10, the browser console showed:

- one `THREE.Clock` deprecation warning, from inside @react-three/fiber 9.8.2, not from our code;
- SwiftShader's "GPU stall due to ReadPixels" driver message.

### Fallbacks and accessibility

- **Visual only.** The canvas wrapper is `role="img"`. Its label says the 3D view is visual only and points to the fleet table, which stays on screen and is the keyboard path to select a robot.
- **No WebGL.** The view is probed before the chunk is downloaded. Without WebGL, a notice is shown and the 2D map stays usable. An error boundary covers a chunk that fails to load or a context that cannot be created. Fiber's own `fallback` is the last layer.
- **Robot ids are rendered as React text**, never as HTML.

### Limits

- Fixed to warehouse-1, like the 2D map. The racks, walls and props are decoration placed around the scenario's paths. The scenario itself has no obstacles, and the robots do not see them.
- **Driving in 3D, short pauses:** when no new pose comes for 200 to 400 ms, the picture stands still for a moment, then goes on. In three runs of 6 s straight ahead there were 1 to 7 pauses over 40 ms, the longest of 217 ms. Some answers repeat the last pose, because the page and the robot each have their own 10 Hz clock. A longer glide would hide the pauses, but show the robot later.
- **Driving in 3D, racks:** a robot driven into a rack is hidden by it. Use the 2D map to get it out. In the east aisle, a roof truss or a lamp can cross the view for a moment.
- The drawn pose lags the data by about the glide time constant. The table and the detail panel always show the raw values.
- The click target is larger than the robot, so robots closer than about 2 m apart (for example two on one dock) can take each other's clicks. The table is exact.
- No keyboard orbit controls. Use the table, or the 2D map, which is keyboard-selectable.
- Tested in Chromium only: headless with software WebGL, plus a visual check of light and dark.

## Where is what

```
src/
  app/          the page after login: top bar, tabs by role
  views/        one file per tab: Overview, Operations, Maintenance, Diagnostics, Registry
  overview/     the cards of the Overview: summary, battery chart, table, alerts, robot detail
  operations/   the robots table of Operations
  floorMap/     the 2D map, and the switch to 3D
  fleet3d/      the 3D view, loaded only when it is opened
  control/      emergency stop, reset and manual driving
  missions/     sending a robot to a point, and the list of missions
  assistant/    the chat with the AI assistant
  fleet/        what every view shares about the robots: the poll, how fresh, how healthy, how it is written
  api/          the calls to the backend
  auth/         login and session
  ui/           icons and the robot drawing
  test/         helpers of the tests
```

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
- the follow camera (`followCamera.test.ts`): at 4,488 poses over the whole floor, it stays inside the building with the whole robot in the picture and forward up, and no rack is between them; and smooth turns against a wall;
- the driven robot in the scene (`FollowScene.test.tsx`), in the real react-three-fiber with a fake renderer: it moves without a React render, less than 150 ms behind its reports; no frame while it stands still; and the camera with reduced motion and after "Reset view";
- the 3D view of Operations (`src/views/Operations3D*.test.tsx`): 2D by default, the Follow button, the hint in 3D, and the driving and the stop when the 3D code or the graphics context is lost;
- the hidden Overview (`src/views/HiddenOverview.test.tsx`): not drawn again by a poll, and no missing sample;
- the glTF robot fit (`robotModelFit.test.ts`): each forward axis turned onto the heading (checked with three.js), the uniform scale, the centring and the floor contact, and the footprint inside the click target and the selection ring;
- the warehouse layout (`warehouseLayout.test.ts`):
  - the distance helpers;
  - the scenario copy checked against `warehouse-1.yaml`;
  - the robots' keep-out area, including a dock return from mid-route;
  - every rack, shelf, prop, lane, loading zone and lamp at least 1.5 m from it and inside the floor, with no two items overlapping;
  - the chargers off the docks;
  - deterministic pallet slots;
  - five deliberately bad placements, each rejected;
- the model fallback (`ModelBoundary.test.tsx`): the code-built robot replaces a model that throws, with one warning per error;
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
- the *No telemetry* state and its banner: all Stale, all Offline, one robot online, never reported, a failed request, back to *Live*, no new announcement at each poll, and the emergency stop still enabled;
- the fleet summary: `computeFleetKpis` on the fixture, with ties, no battery data and an empty snapshot (`kpis.test.ts`); the summary in the dashboard (counts, the lowest-battery click that selects the robot, no live region); and the feed state;
- the session history (`history.test.ts`): the baseline kept apart, a sample that is not newer ignored (StrictMode), eviction by age and by count, no mutation, the range, and the deltas (none without a change, a baseline or a value);
- the chart geometry (`chartGeometry.test.ts`): gaps split the line, the y domain (padding, steps, 0 to 100 %), the time-to-pixel mapping, the monotone curve through every point without overshoot, the area and the nearest sample;
- the table filters (`fleetFilter.test.ts`) on the fixture, with their counts;
- the overview cards (`OverviewCards.test.tsx`):
  - the decorative illustration;
  - no delta for a constant fleet, and "+1 since login" once a robot really starts moving;
  - the alerts in order with their ids as text, the all-clear state, and Details for a role that has Maintenance (with the focus on its tab), none for the observer;
  - the filter pills;
  - Details opening Diagnostics for the admin and selecting the robot for the observer;
  - the chart after two polls and its range pills;
  - the avatar initials;
- the chat panel:
  - the conversation order and bubbles, and a suggested question that sends itself;
  - the thinking indicator and `aria-busy`, Enter versus Shift+Enter, and "New conversation";
  - the refused style and `tools_used`;
  - 429, 503 (which names the missing key), 502/504 and network errors, and the 422 detail;
  - an answer that contains `<img onerror>`, rendered as text;
  - the history limit.
- the maintenance proposal card (`src/assistant/MaintenanceProposal.test.tsx`, ADR-0020):
  - the card from a 200 answer and from a 409 problem (the question goes back into the field);
  - a summary that contains `<img onerror>` and markdown, rendered as text;
  - Approve hidden for OBSERVER and FLEET_OPERATOR, shown for MAINTENANCE_ENGINEER and ADMIN;
  - approve and reject posting exactly `{interrupt_id, decision}` with the bearer token, both buttons disabled in flight, and a new proposal carried by the decision answer;
  - the outcome line taken from `decision_outcome` even when the model's text says otherwise, and the warning when it is missing;
  - the 403, 404 and 409 messages, and "New conversation" keeping the card;
  - `needs_approval` and `decision_outcome` parsing (`src/api/types.test.ts`).
- the views by role (`src/app/views.test.ts`, `src/views/RoleViews.test.tsx`):
  - the role to tabs and home tab mapping, the registry for ADMIN only, and an unknown role getting the overview only;
  - each role's tabs in the rendered app, with no tab row for the observer;
  - tab keyboard navigation (arrows, Home, End, roving tabindex), and the selected robot surviving a tab switch;
  - Operations (`src/views/OperationsView.test.tsx`):
    - the target from a map click, a named point or the fields, and nothing sent before Send;
    - ASSIGNED, the live progress of the right mission only, the cancel, and the failure reasons;
    - the stop: one click, never shown as stopped before the live state says so, 504 and 503, a hung request, a second press, the client timeout, and an offline browser;
    - the reset question, and no control for a role that may not command;
  - Manual driving, with a fake clock:
    - the renders (`src/control/DrivingRenders.test.tsx`): an answer renders neither the missions, the table nor the other markers;
    - the loop (`src/control/driveLoop.test.ts`): the period, a change sent at once, the 500 ms abort, at most 2 waiting, the 1 s and 5 s limits, and which errors end it;
    - hold to move (`src/control/HoldToMove.test.tsx`): every way to let go, two fingers, repeated keys, shortcuts, and the arrows left to the rest of the page;
    - the panel (`src/control/ManualDriving.test.tsx`): the double click, the errors, the release, and the live region that stays quiet;
    - the emergency stop while driving, leaving, and a late "take control" (`src/control/StopAndLeave.test.tsx`);
  - the maintenance watchlist (`src/fleet/health.test.ts`): every threshold at its edge, charging one level lower, status and data rules, the sort order, and the rendered reasons;
  - Diagnostics: telemetry, the registry record, the raw JSON with an `<img onerror>` string rendered as text, and a 404;
  - Registry (`src/api/robots.test.ts` and the component tests):
    - client validation that mirrors the DTO;
    - every POST outcome (201, 200, 409, 400, 403) with a mocked fetch, the request body and the focus after submit;
    - Load more, and the list refresh after a registration.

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

There is no Playwright test for maintenance proposals. A live run needs the model to propose something, which is not deterministic, and an approval writes a work-order row that cannot be deleted (the same reason the registry form is never submitted).

A third Playwright test (`e2e/role-views.spec.ts`) logs in as ADMIN, so it sees every tab. It visits each tab and checks its content, and it **never submits the registration form**. The registry is persistent and has no delete, so a test robot would stay in every list and break the 5-robot checks above. It reads `E2E_ADMIN_EMAIL` and `E2E_ADMIN_PASSWORD`, and is skipped without them. With `E2E_SCREENSHOTS=1`, it rewrites `docs/assets/view-*.png` (light theme, 1440 x 900).

```bash
E2E_ADMIN_EMAIL=admin@robofleet.local E2E_ADMIN_PASSWORD=... pnpm --filter @robofleet/frontend test:e2e
```

A fourth Playwright test (`e2e/missions.spec.ts`, same variables) moves the simulated Robot 1: it sends it to point C, stops it, waits for the E-stopped status, resets it, sends it again with a click on the map, and cancels. The robot must be online, charged and not on a mission. With `E2E_SCREENSHOTS=1` it also writes `docs/assets/view-operations.png`.

A fifth Playwright test (`e2e/manual-driving.spec.ts`, same variables) takes control of Robot 1, drives it with the arrow key, stops it while driving, resets it, takes it again, drives it with a hold button, and releases it. It passed on the running stack on 2026-12-29, in Edge.

The first four tests passed on 2026-12-28 against the live stack, with the built dashboard (`vite preview`). On that very loaded laptop the Vite dev server was too slow: the page did not load within the 90 s limit.

Playwright starts the Vite dev server itself, or reuses one already running. It has no retries, because login is rate-limited to 5 attempts per minute per IP. Traces and videos are off, so the typed password is never recorded.

## Limitations (honest status)

- **Polling, not WebSocket.** `GET /api/v1/robots/live` runs every second with TanStack Query: `refetchInterval: 1000` and `retry: false`.
  - It never polls in a background tab (TanStack's default).
  - A failed poll keeps the last snapshot on screen under an error banner.
  - That is at most 1 UI update per second per robot, except the robot driven by hand: 10 per second, from the answers to its orders. The WebSocket fan-out with conflation (ADR-0010) is still proposed.
- **The token is in memory only.** It lives in React state, never in localStorage or sessionStorage. Reloading the page logs you out. There is no refresh token, so after 15 minutes (`expires_in_s`) the next call gets a 401 and the login screen comes back.
- **Simulated time.**
  - `last_seen_at` is the simulator's clock (scenario epoch 2026-01-01), not wall-clock time, so the UI never compares it with your clock.
  - Each robot's age is measured against the newest `last_seen_at` in the snapshot. A robot more than 5 s behind is flagged as possibly stale.
  - When the whole fleet goes silent together, that lag stops growing. The connectivity sent by the backend (Stale, Offline) is then the only signal, and the header shows *No telemetry*.
- **Simulator restarts.** Since 2026-12-14 (backlog P2-09, ADR-0018) a restarted simulator carries a newer producer boot epoch, so the worker applies its events at once. The simulator replays its scenario clock from 2026-01-01T08:00 on each run, so `last_seen_at` jumps back after a restart; until every robot has sent its first event of the new run (well under a second), the robots already on the new run look far behind the newest `last_seen_at` and can be flagged as possibly stale.
- **The map is fixed to warehouse-1.** The floor plan is copied from the scenario, because the API does not serve site maps yet.
- **Simulation only.** This is not a certified safety system, its emergency stop included, and the UI says so. The assistant is read-only and cannot command robots.
- **The emergency stop needs a session.** When the 15-minute token expires, the login screen replaces the page, stop button included. A robot driven at that moment stops by itself after 0.3 s and waits.
- **The end of the driving can move the robot back on the map** for a moment: the map goes back to the polled position, which can be 1.5 s old.
- **Missions are drawn in the Operations view only** (2D and 3D), not in the Overview.
- **No React-specific lint rules.** `eslint-plugin-react-hooks` is not installed (no dependency without approval). Hook dependency arrays are reviewed by hand.

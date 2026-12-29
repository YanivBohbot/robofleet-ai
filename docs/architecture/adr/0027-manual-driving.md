# ADR-0027: Manual driving with a watchdog in the robot

- **Status:** Accepted (owner, 2026-12-28)
- **Date:** 2026-12-28
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 4 (subset). **Implemented:** the contracts, the simulator (robot side), the backend routes and the dashboard panel (2026-12-29). The panel is tested with a mocked API and was run against the real stack (criteria 9 and 10)
- **Related:** [ADR-0008](0008-control-plane-and-safety-controller.md) (safety controller; this ADR departs from its lease), [ADR-0026](0026-robot-command-channel.md) (the channel this ADR extends), [ADR-0009](0009-simulation-strategy-and-robot-adapter.md) (determinism)

## Context and problem

An operator must be able to drive one robot by hand from the dashboard. Missions do not need the operator once they have started; driving does. If the browser, the network or the backend disappears, the robot must stop by itself.

Two more problems come with it. Storing about 10 orders per second would slow them down. And the dashboard map can be 1.5 s late (telemetry at 2 Hz, then a poll every second), which is too late to drive with.

## Decision

### Two kinds of messages

1. **Taking and releasing control are normal commands**, `START_MANUAL` and `END_MANUAL`, with a `session_id`. They are stored, answered and expire like the others (ADR-0026).
2. **Motion is a new light message, `drive`**, sent about 10 times per second, also to stand still. It is never stored and never answered one by one. The audit trail keeps who took and released control, and when, not each motion order.
3. **The robot sends its position back 10 times per second** in `driving_state`, while a session is active, then once with `ENDED` and the reason.

   | Message | Direction | Content |
   |---|---|---|
   | `drive` | backend to robot | `robot_id`, `session_id`, `sequence`, `expires_at`, `linear_mps`, `angular_radps` |
   | `driving_state` | robot to backend | `robot_id`, `session_id`, `DRIVING`, `HALTED` or `ENDED`, the end reason, the last accepted `sequence`, pose and velocity |

4. **REST from the browser to the backend**, not a second WebSocket. The JWT and the role are checked on every order, and no proxy changes. The answer to each order carries the last `driving_state`, so the browser needs no second poll.

### The robot protects itself

5. **Every order is checked by the robot.** It accepts one only if it is of the current session, has a greater `sequence` than the last one, is not expired, and stays within 1.0 m/s and 1.5 rad/s. Any other order is ignored. It does not count as a sign of life.
6. **A 300 ms watchdog stops the robot.** Its time is the sum of the simulation steps, never a clock. The robot may move up to 300 ms after the last accepted order. At the next step (50 ms) its speed is 0. A newer valid order of the same session moves it again.
7. **After 5 s of silence the session ends and the robot waits where it is** (owner's choice). It never goes back to its patrol or to its dock by itself, even with a low battery. Someone must drive it or send it on a mission.

   | Situation | Result |
   |---|---|
   | Zero speed ordered | The robot stands still, the driver keeps control |
   | 300 ms of silence | `HALTED`: speed 0, the session goes on |
   | 5 s of silence | `ENDED` (`no_orders`), the robot waits |
   | Control released | `ENDED` (`released`), the robot patrols, or goes to its dock if the battery is low |
   | Emergency stop | `ENDED` (`emergency_stop`). After the reset it patrols. Orders of the old session never move it again |
   | Another session starts | `ENDED` (`replaced`), the new session starts at speed 0 |

8. **Taking control is refused** during an emergency stop, while charging or returning to the dock, and **on a mission** (owner's choice: the operator cancels the mission first). It is not refused for a low battery, because driving is the only way to free a waiting robot then. A mission is refused while someone drives (`manual_control_active`).

### Who holds control (implemented in the backend)

9. **One driver per robot, kept in the memory of the backend process** and lost after 5 s of silence. ADR-0008 planned a lease of 30 s in PostgreSQL. We depart from it for three reasons:
   - there is only one backend process, and it already holds the robots' connections;
   - a check in the database for each order would slow it down, and driving would stop with the database;
   - a lease of 30 s would outlive the robot's own session (5 s), and block the robot for nothing.

   Silence means 5 s without a new order sent to the robot, **or** 5 s without a `driving_state` from it. The second condition is needed: a restarted simulator, or a cut, can lose `ENDED`, and the browser would keep alive a session that the robot no longer has. An emergency stop ends the session in the backend at once.
10. **An `ADMIN` may take over from a `FLEET_OPERATOR`**, and anyone may replace their own session, for example after a page reload. The robot does not know users: it accepts any new session from the backend.

### In the dashboard (implemented)

11. **Hold to move.** The robot moves only while an arrow key or a button is held. The speed ordered becomes 0 as soon as the key or button is released, the drive controls or the window lose the focus, the page is hidden, or a context menu opens (the browser's menu can swallow the key up). There is one speed: 0.6 m/s and 1.0 rad/s.
12. **At most 2 motion orders wait for an answer.** A browser opens about 6 connections to one host over HTTP/1.1. The emergency stop and the polls share them, so the page skips an order instead of queuing it. An order that waits for 500 ms is aborted. When the motion ends, the waiting motion orders are aborted and the order to stand still leaves at once.
13. **An emergency stop of the driven robot ends the driving in the page first**, then is sent without any wait.
14. **Leaving is not releasing.** Another robot, another tab, a logout or a closed page only stops the orders: the robot halts after 0.3 s, and the session ends after 5 s. The page does not release the robot, because a release sends it back on patrol, and it must not leave just because someone changed tab.
15. **After 1 s without a confirmed order (a 200) the page says so, and after 5 s it stops driving.** It never takes control again by itself.

## Alternatives

| Option | Why not |
|---|---|
| A WebSocket from the browser | Faster per message, but a second authentication path, a proxy change, and the token is checked only at the opening |
| `drive` as a normal stored command | 10 database writes and 10 answers per second for each driver |
| A lease in PostgreSQL (ADR-0008) | See decision 9. It becomes useful with several backend processes |
| The backend repeats the last order | It would hide a dead browser from the robot. The backend never invents or repeats a motion order |
| The robot patrols again after a cut | Simpler, but a robot that leaves by itself just after its driver was lost is a surprise |
| Cancel the mission when someone takes control | Faster, but it loses a mission without a clear choice |
| Telemetry at 10 Hz for the map | Five times more Kafka and MongoDB traffic for every robot, all the time |

## Consequences

- **Pros:** the stop needs neither the backend, Kafka, the network nor a clock, and is proved step by step in the tests. Stored commands stay few. The driver sees the position of the last 100 ms, plus the network time.
- **Cons:** control is lost when the backend restarts. Two backend replicas would need a shared lease. A waiting robot stays there until someone acts.
- **Limits:**
  - **This is a simulation, not certified functional safety.**
  - No obstacle detection: a robot driven by hand can go through another one. Only the edge of the warehouse holds it back.
  - No acceleration limit: the simulated robot stops at once.
  - The backend sets `expires_at` when it **receives** an order: 0.5 s later. The robot can accept the order until then, so the last motion can end 0.85 s after the reception by the backend in the worst case, not after the click. The clocks of the backend and the simulator must agree.
  - An order delayed in the network before the backend looks new when it arrives. While the session is alive, it can move the robot later than the driver expects. So the dashboard aborts a drive request that is pending for 500 ms (decision 12). An abort does not call back an order that already left the browser: the increasing `sequence` makes the backend drop it if a newer one arrived first.
  - The 300 ms are simulated time. They are real time only with a real-time factor of 1. The simulator logs the real time of each halt, to measure it.
  - `driving_state` gives the pose of the model, also during a simulated pose sensor fault.
  - A session that ends during a cut or a simulated network drop is told after it. A message lost in the cut itself is not sent again.
  - The dashboard draws the driven robot from the answers to its orders. When the driving ends, it goes back to the polled position, which can be 1.5 s old: the robot can jump back on the map for a moment.
  - The page cannot drive after the 15-minute token expires: the login replaces it, and the robot stops by itself.
  - The AI assistant cannot drive. It has no tool for it.

## Acceptance criteria

1. With one accepted order, the robot moves for 300 ms, and its speed is exactly 0 at the next step. **Tested** in the simulator.
2. Repeated, older, late, too fast, not finite and wrong-session orders never move the robot nor keep it moving. **Tested** in the simulator; the backend also refuses or drops them before the robot (**tested**; the expiry is checked by the robot only).
3. With the connection cut, the robot halts, then waits, and never leaves by itself. **Tested** in the simulator.
4. After an emergency stop and its reset, the orders of the old session never move the robot. **Tested** in the simulator.
5. A run without commands gives the same bytes as before (golden run). **Tested**.
6. Killing the backend, then Kafka, while driving on the real stack stops the robot in less than 0.4 s. **Measured** on the development laptop (2026-12-28, simulator at real-time factor 1): 0.344 s after the last accepted order in both cases, the backend killed alone, then killed with Kafka already down. Six halts without a kill took 0.313 to 0.359 s. This is a small sample on one machine, not a guarantee. With only Kafka down, driving goes on: Kafka is not in the control path.
7. Two people take control at the same time: only one succeeds. **Tested** in the backend.
8. No path exists from the AI assistant to `drive`: it has no tool for it.
9. In the dashboard, the end of a key press or of the focus orders speed 0 at once, at most 2 orders wait, and an emergency stop is sent although the drive requests hang. **Tested** with a mocked API. **Checked** on the real stack in Edge and Chrome (2026-12-29): letting go of the key, a click elsewhere, the loss of the window focus, another robot and an emergency stop each ended the motion, and no order followed the reset of the stop.
10. With the backend killed while driving from the dashboard, the robot halted 0.344 s after its last accepted order, and the page ended the driving after about 5 s. **Measured** once on the development laptop (2026-12-29). On that overloaded laptop the page can stall for about 0.2 s, so the watchdog can halt the robot for a moment while a key is held. The next order moves it again.

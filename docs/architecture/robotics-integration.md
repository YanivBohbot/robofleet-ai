# Robotics Integration

> **Status:** Stage A core **Implemented** (P1-08, 2026-12-07): `SimClock`, scenario YAML, unicycle, battery and thermal models, failure injection, `InMemorySink`, deterministic event ids, golden-run test. KafkaSink **Implemented** (P1-09). "Go to this point" missions, a simulated emergency stop and the robot side of the command channel **Implemented** in the simulator (2026-12-27, [ADR-0026](adr/0026-robot-command-channel.md)). The robot side of manual driving, with its 300 ms watchdog, is **Implemented** in the simulator (2026-12-28, [ADR-0027](adr/0027-manual-driving.md)), and so are its backend routes and its dashboard panel (see section 4). Stage A (Python simulator) runs in Phases 1–4, Stages B/C (ROS 2 + Gazebo) in Phase 6, and Stage D (Isaac Sim) is future work and not feasible on current hardware. Last updated 2026-12-29. Decision records: [ADR-0008](adr/0008-control-plane-and-safety-controller.md), [ADR-0009](adr/0009-simulation-strategy-and-robot-adapter.md).

## 1. Staged strategy

| Stage | What | Where it runs | Phase | Exit criterion |
|---|---|---|---|---|
| A | Python asyncio multi-robot simulator | Windows host / container | 1–4 | Deterministic scenarios; drives the whole MVP |
| B | ROS 2 fundamentals + Robotics Gateway (rclpy ↔ platform) | WSL2 Ubuntu 24.04 or OSRF Docker image | 6 | A ROS 2 node's `/odom` and `/battery_state` appear in the dashboard |
| C | Gazebo warehouse with an existing mobile robot model (TurtleBot 4 or 3, verify Jazzy support) | WSL2 (WSLg) / headless | 6 | Teleop moves the Gazebo robot; the watchdog stops it |
| D | NVIDIA Isaac Sim | Cloud GPU only (needs approval) | future | — |

The target ROS 2 distribution is **Jazzy Jalisco** (LTS) on Ubuntu 24.04, paired with **Gazebo Harmonic**. Re-check the official ROS/Gazebo compatibility tables in Phase 6.

## 2. Stage A: simulator design

```mermaid
flowchart TB
  SC["Scenario YAML<br/>seed · robots · map · failure timeline"] --> ENG
  subgraph ENG["Simulation engine (asyncio)"]
    CLK["SimClock<br/>fixed step dt=50 ms<br/>real_time_factor (0 = as fast as possible)"]
    subgraph RB["Robot × N"]
      KIN["Kinematics: unicycle model<br/>x += v cos(yaw) dt · y += v sin(yaw) dt · yaw += w dt"]
      BAT["Battery: drain = idle + k·|v| + motor load; charging at docks"]
      TH["Thermal: first-order toward ambient + load"]
      SYS["CPU/mem/latency: seeded noise"]
      FLT["Fault injector: sensor null, motor FAULT, error codes, network drop"]
      SAFE["Safety controller: speed limit · mission acceptance · E-stop latch<br/>watchdog and speed limits of manual driving"]
      NAV["Mission executor: go to one point"]
    end
  end
  ENG --> PORT{{"TelemetrySink port"}}
  PORT --> KS["KafkaSink (runtime)"]
  PORT --> MS["InMemorySink (tests)"]
  CH["Command channel (WebSocket, ADR-0026)<br/>expiry check, wall clock"] --> SAFE
```

**Determinism:**
- Each robot has its own `numpy.random.Generator(PCG64(seed + robot_index))`.
- All time comes from `SimClock`, never `time.time()`.
- `occurred_at = scenario_epoch + sim_time`.

With the same seed and scenario, `InMemorySink` gets a byte-identical event sequence, and that is a Phase 1 test (`test_golden_run_matches_recorded_hash`). `event_id` is **always** a UUIDv7 whose time field is `occurred_at` and whose 74 random bits come from a per-robot seeded generator, so ids are both time-ordered and reproducible (no UUID library, no OS randomness). Each robot has two seeded streams, physics/noise and ids, derived from `SeedSequence([seed, robot_index])`, so adding an id never shifts the sensor noise. When the run has a boot epoch (ADR-0018, Kafka mode or `--boot-epoch`), the id stream is seeded from `(seed, robot_index, boot_epoch)` instead: `occurred_at` repeats on every run (fixed scenario epoch), so only this keeps a restarted run from reusing the previous run's `event_id`s. The physics stream and the golden run (no boot epoch) are unchanged.

**Failure windows** are half-open, `[at_s, at_s + duration_s)`. During a `network_drop` the robot keeps moving and its events are still built (the shared sequence advances), but none leaves the robot: consumers see the gap in `sequence` and in time.

**Scenario format (implemented, abbreviated; the full file is [`scenarios/warehouse-1.yaml`](../../apps/simulator/scenarios/warehouse-1.yaml)):**

```yaml
name: warehouse-1
seed: 42
epoch: '2026-01-01T08:00:00Z'   # occurred_at = epoch + sim time
site: warehouse-1
dt_ms: 50
real_time_factor: 1.0           # 0 = as fast as possible
telemetry_hz: 2                 # must be a whole number of dt_ms steps
heartbeat_hz: 1
map: { width_m: 40, height_m: 25, docks: [[1.0, 1.0], [1.0, 4.0]], waypoints: { A: [10.0, 5.0], B: [30.0, 5.0] } }
robots:
  - { robot_id: rbt-sim-amr-0001, serial: SIM-AMR-0001, model: sim-amr-v1,
      start: { x_m: 2.0, y_m: 2.0, yaw_rad: 0.0 }, route: [A, B], dock: 0 }
failures:
  - { type: network_drop, at_s: 60, duration_s: 30, robot_id: rbt-sim-amr-0003 }
  - { type: sensor_fault, at_s: 120, duration_s: 45, robot_id: rbt-sim-amr-0002, sensor: temperature }
```

**Network drop semantics:** during a drop the robot keeps simulating. Telemetry is **not** buffered for backfill in the MVP, so the gap stays visible. Store-and-forward backfill is a documented Phase 6 option.

## 3. Conventions that make Stage B mechanical

| Convention | Value | ROS reference |
|---|---|---|
| Units | SI (m, s, rad, m/s, °C as an explicit exception) | REP-103 |
| Axes | x forward, y left, z up; yaw counter-clockwise | REP-103 |
| Frames | `map` (global, fixed) → `odom` (continuous, drifts) → `base_link` (robot body) | REP-105 |
| Pose in events | `map` frame (x_m, y_m, yaw_rad) | `geometry_msgs/Pose2D`-like |
| Velocity in events | body frame (`linear_x_mps`, `angular_z_radps`) | `geometry_msgs/Twist` |
| Battery | percentage 0–100 (ROS uses 0–1, so the gateway converts it) | `sensor_msgs/BatteryState` |
| Joints | name, position (rad), velocity, effort | `sensor_msgs/JointState` |

## 4. Control plane and simulated safety controller (Phase 4)

This is a simulated safety controller, not certified functional safety.

| Part | Status |
|---|---|
| Emergency stop latch: speeds at 0 from the next step until the reset, in every mode | **Implemented** in the simulator (`safety_controller.py`) |
| Speed limit applied to every motion | **Implemented** in the simulator |
| "Go to this point" missions: accepted or refused locally, cancelled, failed on a stop or a low battery | **Implemented** in the simulator; stored and followed by the backend |
| Geofence | **Partly implemented**: a destination outside the warehouse is refused, and the robot model never leaves the map. No finer zones |
| Command channel, robot side: expired and repeated commands are not executed (a late emergency stop is), reconnection, simulated network drop | **Implemented** in the simulator (`command_channel.py`) |
| Command channel, backend side | See [ADR-0026](adr/0026-robot-command-channel.md) |
| `command.*` and `mission.*` Kafka events | Proposed, with their first consumer |
| Manual driving, robot side: session, sequence, expiry and speed checks, 300 ms watchdog, wait after 5 s of silence, position sent back at 10 Hz | **Implemented** in the simulator (`safety_controller.py`, `manual_driving.py`, `driving_reports.py`, [ADR-0027](adr/0027-manual-driving.md)) |
| Manual driving, backend side: one driver per robot, checks on every order, routes to take control, drive and release | **Implemented** in the backend (`modules/control`, ADR-0027) |
| Manual driving, dashboard panel: hold to move, 10 orders per second, at most 2 waiting | **Implemented** in the dashboard (`apps/dashboard/src/control`, ADR-0027) |
| Acceleration limit | Proposed |
| Obstacle detection | Not planned |

The robot reports a mission ended by a stop or a low battery as `FAILED` with a reason. The backend stores the same outcome (2026-12-28). `INTERRUPTED`, in the target [mission state machine](domain-model.md#5-mission-state-machine-phase-4), comes with reassignment.

**Manual driving** ([ADR-0027](adr/0027-manual-driving.md)). The part between the backend and the robot is defined by the contracts, and both sides are **Implemented**. The backend routes for the browser and the dashboard panel that calls them are **Implemented** too:

```mermaid
sequenceDiagram
  participant UI as Operator UI (Implemented)
  participant C as Control module (Implemented)
  participant R as Robot in the simulator (Implemented)
  UI->>C: take control (robot 3)
  C->>R: command START_MANUAL (session)
  R-->>C: command_result ACCEPTED
  loop every 100 ms, also to stand still
    UI->>C: speeds, session, sequence n
    C->>C: role · holder · sequence · limits
    C->>R: drive (session, sequence n, expires in 500 ms)
    R->>R: session · sequence · expiry · limits
    R-->>C: driving_state DRIVING (pose, velocity)
    C-->>UI: last known position
  end
  Note over UI,C: the browser or the backend is lost
  R->>R: 300 ms without a valid order: speed 0 at the next step
  R-->>C: driving_state HALTED
  R->>R: 5 s without a valid order: the session ends, the robot waits
  R-->>C: driving_state ENDED (no_orders)
```

Motion orders are not stored and never go through Kafka. Taking and releasing control are normal commands, so they are in the audit trail. A session that ends by itself (`no_orders`) is not a command.

**Safety controller invariants:**
- It runs inside the simulator process.
- It does no I/O in the decision path.
- It never waits on Kafka, the backend or an LLM.
- When in doubt, it stops.
- The watchdog counts simulation steps, never a clock.

The simulator tests cut the connection while a robot is driven and check that its speed is 0 at the first step after 300 ms. On the real stack, killing the backend while a robot was driven stopped it 0.344 s after its last accepted order, with and without Kafka (**measured** once each on the development laptop, 2026-12-28; the target is 0.4 s, see [ADR-0027](adr/0027-manual-driving.md)).

**Channel:** a WebSocket opened by the robot side to the backend, one connection for all the robots of a simulator ([ADR-0026](adr/0026-robot-command-channel.md)). Today it carries missions, manual driving, and the emergency stop, whose reset comes from the dashboard. A real robot must keep a physical stop and reset. In Phase 6 the same channel terminates in the Robotics Gateway, which converts `drive` orders into `geometry_msgs/Twist` on `/cmd_vel` for the Gazebo robot.

## 5. Stage B: Robotics Gateway (Phase 6)

```mermaid
flowchart LR
  subgraph ROS["ROS 2 graph (DDS)"]
    R1["/odom (nav_msgs/Odometry)"]
    R2["/battery_state (sensor_msgs/BatteryState)"]
    R3["/joint_states"]
    R4["/tf, /tf_static"]
    R5["/cmd_vel (geometry_msgs/Twist)"]
    R6["/camera/image_raw"]
  end
  GW["Robotics Gateway (Python, rclpy)<br/>QoS: sensor data = best effort, depth 5<br/>commands = reliable"]
  R1 & R2 & R3 & R4 --> GW
  GW --> R5
  GW -- "envelope events" --> K[(Kafka)]
  GW <-- "command channel" --> CTRL[Control]
  R6 --> WR["WebRTC media server (P6)"] --> UI[Browser]
```

ROS 2 topics covered in Phase 6: nodes, topics, publishers/subscribers, services, actions (Nav2 `NavigateToPose` for missions), messages, QoS profiles (reliable vs best-effort, history depth, durability), TF2 lookups (`map → base_link`), and lifecycle nodes.

## 6. Hardware feasibility

The dev machine has Intel UHD graphics and no NVIDIA GPU.
- Gazebo Harmonic: works with software or D3D12 rendering through WSLg, at a low frame rate. Run headless for CI.
- Isaac Sim: needs an RTX-class NVIDIA GPU, so it is not feasible here. The only path is a cloud GPU instance, with cost approval.

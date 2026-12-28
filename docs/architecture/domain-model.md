# Domain Model

> **Status:** Proposed (Phase 0). Robot and connectivity are built in Phases 1–2. Mission, command, lease and incident are built in Phase 4; a subset of the mission state machine is **implemented** (section 5). Last updated 2026-12-28.

## 1. Bounded contexts

| Context | Owner (initial → target) | Core aggregates |
|---|---|---|
| Identity & Access | backend `auth` module → Identity svc / OIDC | User, Role |
| Fleet | backend `fleet` module → Fleet svc | Robot, Site |
| Telemetry | telemetry-worker (Python) | TelemetrySample (value object stream), LiveState (read model) |
| Mission | backend `mission` module (P4) → Mission svc | Mission |
| Control | backend `control` module (P4) → Control svc (first extraction) | ControlSession (lease), Command |
| Incident | backend `incident` module (P4) | Alert, Incident |
| Analytics | Analytics svc (Python) | read models only |
| AI Ops | Agentic AI svc (Python) | Conversation, Proposal |

## 2. Class view (main aggregates)

```mermaid
classDiagram
  class Robot {
    robot_id: RobotId
    serial_number (unique)
    model
    site_id
    capabilities: Capability[]
    firmware_version
    software_version
    lifecycle_state: ACTIVE|MAINTENANCE|DECOMMISSIONED
    registered_at
  }
  class LiveState {
    <<read model, Redis>>
    connectivity: ConnectivityState
    operational_status
    pose: Pose2D
    battery_percentage
    temperature_c
    last_seen_at
  }
  class Mission {
    mission_id
    type: TRANSPORT|INSPECT|MONITOR|GOTO|CHARGE
    priority: 1..5
    required_capabilities
    waypoints
    state: MissionState
    assigned_robot_id?
    attempt
    version
  }
  class ControlSession {
    session_id
    robot_id
    operator_id
    lease_expires_at
    last_sequence
    state: ACTIVE|RELEASED|EXPIRED|PREEMPTED
  }
  class Command {
    command_id
    session_id
    type: MOVE|STOP|START|ESTOP
    params
    sequence
    expires_at
    state: CommandState
  }
  class Incident {
    incident_id
    severity: SEV1..SEV4
    state: OPEN|ACKNOWLEDGED|RESOLVED
    robot_ids
    timeline[]
  }
  Robot "1" -- "1" LiveState
  Robot "1" -- "0..*" Mission : executes
  Robot "1" -- "0..1" ControlSession : active lease
  ControlSession "1" -- "0..*" Command
  Robot "1" -- "0..*" Incident
```

## 3. Robot connectivity state machine (Phase 2)

The telemetry worker's liveness monitor owns this state machine. Time is measured on **event time** (`occurred_at` watermark per partition), not on the wall clock. That way a worker restart or lag doesn't make the fleet flap ([ADR-0012](adr/0012-reliability-baseline.md)).

```mermaid
stateDiagram-v2
  [*] --> UNKNOWN: registered, no heartbeat yet
  UNKNOWN --> ONLINE: first heartbeat
  ONLINE --> STALE: no heartbeat for 3 s
  STALE --> ONLINE: heartbeat
  STALE --> OFFLINE: no heartbeat for 10 s / emit robot.disconnected
  OFFLINE --> ONLINE: heartbeat / emit robot.connected
```

Only ONLINE↔OFFLINE transitions emit lifecycle events. STALE is visible in the live state and the UI only, so short glitches don't produce noisy events.

## 4. Operational status (reported by the robot)

`IDLE · MOVING · EXECUTING_MISSION · CHARGING · ERROR · EMERGENCY_STOPPED · MAINTENANCE`. A change emits `robot.status.changed`. The worker detects it by comparing the status with the previous live state.

## 5. Mission state machine (Phase 4)

**Implemented** (2026-12-28, [ADR-0026](adr/0026-robot-command-channel.md)), in `apps/backend/src/modules/mission`: a mission is created for a chosen robot, so it starts `ASSIGNED`.

| From | To |
|---|---|
| `ASSIGNED` | `IN_PROGRESS`, `COMPLETED`, `FAILED`, `CANCELLED` (the robot's start confirmation can be lost, so every end is possible) |
| `IN_PROGRESS` | `COMPLETED`, `FAILED`, `CANCELLED` |

The last three are final. An emergency stop or a low battery makes the mission `FAILED`, with a reason. A disconnected robot keeps its mission: it finishes alone, and its next `hello` repairs the state. `version` increases at each change.

**Still Proposed:** `CREATED`, `INTERRUPTED`, reassignment, priorities, and the `mission.*` events with their outbox. The full target:

```mermaid
stateDiagram-v2
  [*] --> CREATED
  CREATED --> ASSIGNED: capability + battery + connectivity check ok
  CREATED --> CANCELLED
  ASSIGNED --> IN_PROGRESS: robot accepted and started
  ASSIGNED --> CREATED: robot rejected / unassigned
  ASSIGNED --> CANCELLED
  IN_PROGRESS --> COMPLETED
  IN_PROGRESS --> FAILED: robot error
  IN_PROGRESS --> INTERRUPTED: disconnect / E-stop / low battery
  IN_PROGRESS --> CANCELLED: operator cancel (robot confirms stop)
  INTERRUPTED --> IN_PROGRESS: same robot recovers within grace period
  INTERRUPTED --> CREATED: reassign (attempt += 1)
  INTERRUPTED --> FAILED: max attempts reached
  COMPLETED --> [*]
  FAILED --> [*]
  CANCELLED --> [*]
```

| Transition | Guard | Event |
|---|---|---|
| → CREATED | valid request, priority 1–5 | `mission.created` |
| CREATED → ASSIGNED | robot ONLINE, has the required capabilities, battery ≥ mission threshold, no active mission | `mission.assigned` |
| ASSIGNED → IN_PROGRESS | robot ack | `mission.started` |
| → COMPLETED | robot reports 100% plus done | `mission.completed` |
| → FAILED | robot error, or attempts exhausted | `mission.failed` |
| → CANCELLED | operator with role ≥ FLEET_OPERATOR | `mission.cancelled` |
| IN_PROGRESS → INTERRUPTED | `robot.disconnected`, E-stop, low battery | `mission.interrupted` (**proposed addition** to the brief's taxonomy). It is *not* `mission.failed`, so analytics never count a recoverable interruption as a failure |
| INTERRUPTED → IN_PROGRESS / CREATED | the same robot recovers within the grace period / reassignment | `mission.resumed` / `mission.assigned` (with `attempt`) |

Every transition increments `version` (`aggregate_version` in the envelope) and is written together with its outbox row in **one transaction**.

## 6. Command state machine (Phase 4)

```mermaid
stateDiagram-v2
  [*] --> REQUESTED
  REQUESTED --> REJECTED: no lease / role / invalid / expired
  REQUESTED --> ACCEPTED: authorized + validated
  ACCEPTED --> DISPATCHED: sent on robot channel
  DISPATCHED --> EXECUTED: robot ack ok
  DISPATCHED --> FAILED: robot nack / safety controller refused
  DISPATCHED --> EXPIRED: no ack before expires_at
  ACCEPTED --> EXPIRED: channel down before dispatch
  REJECTED --> [*]
  EXECUTED --> [*]
  FAILED --> [*]
  EXPIRED --> [*]
```

Kafka events: `command.requested`, `command.accepted`, `command.rejected`, `command.executed`, and `command.failed` (which covers FAILED and EXPIRED with a reason). They are **audit records only**. The command itself travels on the direct channel.

## 7. Control session and lease (Phase 4)

- At most one ACTIVE session per robot. This is enforced by a Postgres partial unique index on `(robot_id) WHERE state='ACTIVE'`. Redis only mirrors the TTL.
- The lease lasts 30 s (proposed) and the operator UI renews it every 10 s. A missed renewal moves the session to EXPIRED, and the robot's watchdog stops it on its own.
- Preemption is allowed only from a higher role (ADMIN over FLEET_OPERATOR). It is audited.

## 8. Incident lifecycle (Phase 4)

`OPEN → ACKNOWLEDGED → RESOLVED`, with a timeline of correlated alerts. Correlation rule: alerts for the same robot within a 5-minute window attach to the open incident.

## 9. Ubiquitous language

| Term | Meaning |
|---|---|
| Heartbeat | 1 Hz liveness signal, independent of the telemetry rate |
| Telemetry sample | One snapshot of a robot's sensors at `occurred_at` |
| Live state | Latest known state per robot. Redis read model, rebuildable from Kafka |
| Lease | Exclusive, time-bounded right of one operator to command one robot |
| Watchdog | Simulator-side timer that stops the robot when operator keepalives stop |
| E-stop latch | Emergency stop that stays engaged until explicitly reset locally |
| Proposal | AI-generated suggested action that requires human approval and normal validation |

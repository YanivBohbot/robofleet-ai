# Functional Requirements

> **Status:** Proposed (Phase 0). Each requirement carries its delivery phase. Last updated 2026-12-29.
> IDs are stable. Backlog stories reference them ([backlog.md](../roadmap/backlog.md)).

## FR-FLT: Fleet management

| ID | Requirement | Phase |
|---|---|---|
| FR-FLT-01 | Register a robot (serial number, model, site, capabilities, firmware/software versions). Registration is idempotent by serial number. | 1 |
| FR-FLT-02 | List and get robots with filters by site, model, connectivity state and operational status. | 1 |
| FR-FLT-03 | Expose the latest live state per robot (pose, battery, temperature, status, connectivity, last seen). | 1 |
| FR-FLT-04 | Track connectivity `UNKNOWN → ONLINE → STALE → OFFLINE` from heartbeats (default 1 Hz; STALE after 3 s, OFFLINE after 10 s; configurable). | 2 |
| FR-FLT-05 | Keep the robot lifecycle history (registered, connected, disconnected, status changes). | 2 |
| FR-FLT-06 | Update robot configuration, decommission a robot. | 4 |
| FR-FLT-07 | Group robots into sites and zones. | 4 |

## FR-TEL: Telemetry

| ID | Requirement | Phase |
|---|---|---|
| FR-TEL-01 | Ingest telemetry (battery, temperature, pose, velocity, acceleration, motors, joint states, CPU, memory, latency, connectivity, error codes, mission progress) through Kafka. | 1 |
| FR-TEL-02 | Validate every event against the versioned contracts. Invalid events go to the DLQ. | 1 (validation), 2 (DLQ) |
| FR-TEL-03 | Configurable telemetry frequency per robot (0.2 to 20 Hz) and a fixed heartbeat rate. | 1 |
| FR-TEL-04 | Represent simulated sensor failures explicitly (`null` value plus `sensor_faults`). | 1 |
| FR-TEL-05 | Persist telemetry history (MongoDB time-series, 30-day TTL proposed). | 2 |
| FR-TEL-06 | Deduplicate telemetry by `event_id`. | 2 |
| FR-TEL-07 | Aggregate over time windows (1 min / 1 h) for analytics. | 4–8 |

## FR-RT: Live visualization

| ID | Requirement | Phase |
|---|---|---|
| FR-RT-01 | Push live robot state and lifecycle changes to authenticated browsers over WebSocket, conflated to 2–5 Hz per robot. | 3 |
| FR-RT-02 | Fleet overview table, robot detail page, 2D warehouse map, live sensor charts. | 3 |
| FR-RT-03 | Camera feeds through WebRTC (Gazebo virtual camera). Raw video never goes through Kafka. | 6 |

## FR-MIS: Missions

> **Status (2026-12-28, [ADR-0026](../architecture/adr/0026-robot-command-channel.md)):** partly **implemented** in the backend. FR-MIS-01: one target point, no type, priority, zone or waypoints. FR-MIS-02: the operator chooses the robot, and the checks are done. FR-MIS-03: without CREATED and INTERRUPTED. FR-MIS-04: cancel only, no reassignment. FR-MIS-05: the `missions` and `commands` tables. The rest is Proposed.

| ID | Requirement | Phase |
|---|---|---|
| FR-MIS-01 | Create a mission (type, priority, target waypoints or zone, required capabilities). | 4 |
| FR-MIS-02 | Assign it to a robot after checking capabilities, connectivity, battery and status. | 4 |
| FR-MIS-03 | Explicit state machine: CREATED, ASSIGNED, IN_PROGRESS, COMPLETED, FAILED, CANCELLED, INTERRUPTED ([domain-model.md](../architecture/domain-model.md)). | 4 |
| FR-MIS-04 | Cancel, and reassign after an interruption (bounded attempts). | 4 |
| FR-MIS-05 | Mission history and audit trail. | 4 |

## FR-CTL: Teleoperation and control

> **Status (2026-12-29, [ADR-0027](../architecture/adr/0027-manual-driving.md)):** partly **implemented**. FR-CTL-01: one driver per robot, in the backend's memory and not a stored lease. FR-CTL-02: velocity orders and the emergency stop. FR-CTL-04: the watchdog; the emergency stop is reset from the dashboard. FR-CTL-05: with the session id in place of the lease ID. The lifecycle of FR-CTL-03 is Proposed.

| ID | Requirement | Phase |
|---|---|---|
| FR-CTL-01 | Control session with an exclusive, renewable **lease** per robot. Only a higher role can preempt it, and preemption is audited. | 4 |
| FR-CTL-02 | Commands: move (velocity, direction), stop, start, E-stop. Each has `expires_at`, a sequence number and the lease ID. | 4 |
| FR-CTL-03 | Command lifecycle REQUESTED → ACCEPTED/REJECTED → DISPATCHED → EXECUTED/FAILED/EXPIRED, with acknowledgements. | 4 |
| FR-CTL-04 | Simulator-side watchdog stops the robot when the operator keepalive is lost. The E-stop latch needs a local reset. | 4 |
| FR-CTL-05 | Expired, replayed or lease-less commands are rejected by both the backend and the simulator. | 4 |

## FR-INC: Incidents and alerts

| ID | Requirement | Phase |
|---|---|---|
| FR-INC-01 | Deterministic rules: low battery, overheating, missing heartbeat, mission failure, abnormal readings. | 4 |
| FR-INC-02 | Incidents with severity (SEV1–SEV4), timeline, acknowledgement and resolution. | 4 |
| FR-INC-03 | Correlate related alerts into a single incident (same robot plus a time window). | 4 |
| FR-INC-04 | Operator notifications (in-app first). | 4–5 |

## FR-ANA: Analytics

| ID | Requirement | Phase |
|---|---|---|
| FR-ANA-01 | Availability, utilization, mission success rate and duration, battery consumption, failure frequency, downtime. | 4–8 |
| FR-ANA-02 | Telemetry throughput, command ack latency, MTTD, MTTR. | 4–8 |

## FR-AI: AI operations assistant

| ID | Requirement | Phase |
|---|---|---|
| FR-AI-01 | A supervisor routes questions to the Fleet, Diagnostics, Knowledge, Mission Planning and Reporting agents. | 7 |
| FR-AI-02 | Grounded answers with source references (RAG). | 7 |
| FR-AI-03 | Operational actions are structured **proposals** that need human approval and deterministic validation. | 7 |

## FR-SEC: Identity and access

| ID | Requirement | Phase |
|---|---|---|
| FR-SEC-01 | Login with JWT. Roles ADMIN, FLEET_OPERATOR, ROBOTICS_ENGINEER, MAINTENANCE_ENGINEER, OBSERVER. | 1 |
| FR-SEC-02 | RBAC on every endpoint and on the WebSocket handshake. | 1 / 3 |
| FR-SEC-03 | Resource-level authorization (site scoping). | 5 |

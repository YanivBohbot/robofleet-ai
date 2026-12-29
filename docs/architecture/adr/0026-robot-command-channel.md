# ADR-0026: Robot command channel over WebSocket, missions and emergency stop first

- **Status:** Accepted (owner, 2026-12-27: Phase 4 plan approved)
- **Date:** 2026-12-27
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 4 (subset): the command channel, the emergency stop and missions are implemented in the simulator and the backend (2026-12-28). Manual driving uses the same channel: [ADR-0027](0027-manual-driving.md)
- **Related:** [ADR-0008](0008-control-plane-and-safety-controller.md) (separate control plane; this ADR picks the channel it left open), [ADR-0011](0011-security-model.md) (login), [ADR-0018](0018-producer-boot-epoch.md) (restarted simulator)

## Context and problem

Data flows only from the robots to the platform. Operators must be able to send a robot to a point and to stop it. ADR-0008 asks for a direct channel, opened by the robot, that never uses Kafka. It left the technology open: WebSocket or gRPC.

## Decision

1. **WebSocket**, opened by the simulator to the backend at `/api/v1/robot-channel`, on the same port as the REST API. One connection carries all the robots of a simulator process, as the Robotics Gateway will do in Phase 6.
2. **Only the simulator's service account may open it.** The token is checked before the connection is accepted, not after.
3. **Four messages**, defined as JSON Schemas (`packages/event-contracts/schemas/robot-channel/`) and wrapped as `{ "event": ..., "data": ... }`, the format of Nest's `WsAdapter`:

   | Message | Direction | Content |
   |---|---|---|
   | `command` | backend to robot | `command_id`, `robot_id`, `expires_at`, one of `START_MISSION`, `CANCEL_MISSION`, `EMERGENCY_STOP`, `RESET_EMERGENCY_STOP`, and the mission's id and target when needed |
   | `command_result` | robot to backend | `command_id`, `ACCEPTED` or `REJECTED`, and the reason |
   | `mission_finished` | robot to backend | `mission_id`, `COMPLETED`, `FAILED` or `CANCELLED`, and the reason |
   | `hello` | robot to backend, first message of each connection | For each robot: emergency stop, active mission, last finished mission |

4. **The robot has the last word.** Its safety controller checks every command again and can refuse one that the backend accepted.
5. **A command expires after 2 seconds, and a repeated `command_id` is not executed twice.** The robot answers it again with the first result. An emergency stop is the exception: a late one is still executed, because stopping is always safe.
6. **No answer is not a success.** Without a `command_result` in time, the API says that the robot did not confirm. It never says "stopped".
7. **After a cut, `hello` repairs the state.** The backend compares it with its own missions: a mission that finished during the cut is closed with its real outcome, and a mission the robot no longer knows (a restarted simulator) becomes `FAILED`.
8. **Every command is stored in PostgreSQL**: who, when, which robot, and the result.
9. **A failure while handling a robot's report never closes the connection.** The backend tries the same `hello` or `mission_finished` again every 5 seconds, and the next ones wait behind it. Commands and their answers do not wait: stopping must not depend on the database.

## What changes from earlier documents

- **No lease for missions and stops.** A lease protects manual driving, where one operator holds a robot. Here the backend and the robot both allow one active mission per robot. For manual driving, see [ADR-0027](0027-manual-driving.md).
- **No `command.*` and `mission.*` Kafka events yet, so no outbox.** Nothing would read them. The PostgreSQL tables are the audit trail. They come with their first consumer.
- **The emergency stop is reset from the dashboard.** ADR-0008 asks for a reset at the robot, which a simulator does not have. A real robot must keep a physical reset.
- **A robot finishes its mission alone when the backend is lost.** It navigates by itself. The 300 ms watchdog of ADR-0008 is for manual driving: [ADR-0027](0027-manual-driving.md) defines it.

## Alternatives

| Option | Why not |
|---|---|
| gRPC bidirectional stream | Strong contracts, but a second server and port, Protobuf next to our JSON Schemas, and no direct use from a browser later |
| Server-Sent Events plus REST answers | No new library, but two half channels to keep in step, and manual driving needs a real two-way one |
| MQTT | A fleet standard, but one more broker to run |
| Kafka | Forbidden by ADR-0008 |

## Consequences

- **Pros:** one port and one login; fits the later manual driving and ROS 2 gateway; a cut cannot leave a mission "in progress" for ever.
- **Cons:** the connection lives in one backend process. Two backend replicas would need a way to find the one that holds the robot.
- **Risks:** an emergency stop from the dashboard needs the backend and the network. A real robot needs a button on it. **This is a simulation, not certified functional safety.**
  - With the database down, an open connection still carries a stop. A robot that loses its connection cannot reconnect until the database is back, because the account is checked there.
  - On Kubernetes, the readiness probe needs PostgreSQL and Redis: an outage of one takes the only backend pod out of the Service, and the stop route with it. Not changed here.
  - During a rolling update, the robots stay on the old pod until it ends.

## Acceptance criteria

1. A connection without a token, with a bad token or with another account is refused before it opens.
2. An expired or repeated command is not executed, except the late emergency stop.
3. The robot stops at its next step (50 ms) and refuses missions until the reset.
4. A mission that ends while the backend is down is closed with its real outcome after the reconnection.
5. No path exists from the AI assistant to this channel.

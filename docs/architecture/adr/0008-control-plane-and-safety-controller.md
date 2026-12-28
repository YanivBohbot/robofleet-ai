# ADR-0008: Separate control plane with a local simulated safety controller

- **Status:** Accepted (2026-12-06); channel technology decided at Phase 4 start
- **Date:** 2026-12-06
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 4. The channel is chosen in [ADR-0026](0026-robot-command-channel.md). [ADR-0027](0027-manual-driving.md) defines manual driving and departs from this ADR on two points: who drives is kept in the memory of the backend instead of a 30 s lease in Postgres, and there is no acceleration limit yet

## Context and problem
Motion commands need low, bounded latency and must **fail safe**:
- Kafka batches, has no per-message deadline, and would make the robot depend on broker and cloud availability.
- An LLM must never be in the path.

## Decision
- Commands travel on a **direct, robot-initiated channel** (WebSocket or gRPC bidi stream, decided in Phase 4) between the Control module and the robot (the simulator now, the Robotics Gateway in P6).
- `command.*` events go to `control.commands.v1` through the **outbox** for **audit and workflow only**.
- The **local safety controller** inside the simulator is deterministic and has no network dependency. It provides:
  - a deadman watchdog (300 ms, proposed);
  - velocity and acceleration clamps;
  - a geofence;
  - an E-stop latch that needs a local reset;
  - re-validation of lease, sequence and expiry (defense in depth).
- **Leases:** stored in Postgres as the source of truth, TTL 30 s, renewed by heartbeat, exclusive per robot, with audited preemption by a higher role.
- **Disclaimer:** simulated safety, not certified functional safety.

## Alternatives
- **Commands over Kafka:** forbidden by the brief, and unsafe (latency, coupling).
- **MQTT broker:** an industry standard for fleets, but one more broker. Reconsider for the Robotics Gateway.
- **Cloud-side safety checks only:** they fail exactly when the network fails.

## Consequences
- **Pros:** a deterministic local stop; the control and data planes scale and fail independently; a full audit trail.
- **Cons:** a second protocol to secure and operate; connection management in Control (the first extraction candidate).
- **Risks:** the audit record and the actual dispatch disagree after a crash. Mitigated by reconciling against robot acks; the robot ack is the source of truth for execution.

## Acceptance criteria
- Killing the backend and Kafka mid-teleop stops the simulated robot within the watchdog window.
- Expired, replayed or lease-less commands are rejected by both the backend and the simulator.
- No code path exists from the AI service to the command channel.

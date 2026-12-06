# ADR-0009: Python simulator first, with ROS-compatible conventions and an adapter port

- **Status:** Accepted (2026-12-06)
- **Date:** 2026-12-06
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 1 (core), Phase 4 (missions, safety), Phase 6 (ROS 2 / Gazebo)

## Context and problem
The platform must be built and tested without hardware or an NVIDIA GPU, and still be ready for ROS 2 / Gazebo and other robot platforms.

## Decision
- **Stage A: a Python asyncio simulator.**
  - A `SimClock` (fixed step, configurable real-time factor).
  - A seeded RNG per robot.
  - YAML scenarios with failure timelines.
  - Unicycle kinematics; battery, thermal and system models.
  - Fault injection: sensor faults, motor faults, network drop.
- **ROS conventions from day 1:** SI units, REP-103 axes, REP-105 frames, poses in `map`.
- **A `TelemetrySink` port** (`KafkaSink`, `InMemorySink`). The Phase 6 Robotics Gateway maps ROS 2 topics into the same envelope, and becomes the only robot-facing producer.
- Stages B/C (ROS 2 Jazzy + Gazebo Harmonic) run in WSL2 or Docker. Stage D (Isaac) is out of scope locally.

## Alternatives
- **Gazebo/ROS 2 from day 1:** realistic, but heavy on this laptop, with slow feedback and a steep curve before any backend exists.
- **SimPy:** good for discrete events, awkward for continuous kinematics.
- **Recorded datasets only:** no command loop.

## Consequences
- **Pros:** fast, deterministic, CI-friendly, Windows-native; failure injection is first-class.
- **Cons:** simplified physics; custom code to maintain.
- **Risks:** semantic drift from ROS. Mitigated by the conventions and the adapter port.

## Acceptance criteria
Same seed and scenario → a byte-identical event sequence in `InMemorySink`. The `network_drop` scenario reproduces the same disconnect and recovery timestamps.

# robofleet-simulator

> **Status:** core **implemented** (P1-08). It covers the sim clock, scenarios, robot models, failure injection, deterministic events and an `InMemorySink`. The KafkaSink and backend registration are **proposed** for P1-09. The safety controller and missions are **proposed** for Phase 4. Design: [robotics-integration.md](../../docs/architecture/robotics-integration.md), [ADR-0009](../../docs/architecture/adr/0009-simulation-strategy-and-robot-adapter.md).

This is a Stage A simulator: a deterministic, multi-robot telemetry source that runs without hardware, ROS or a GPU. **It simulates; it is not certified functional safety.**

## Run

```bash
uv run robofleet-sim robotics/python-simulator/scenarios/warehouse-1.yaml --duration-s 10 --real-time-factor 0
```

The events go to stdout as JSON lines, and a summary (`steps= emitted= dropped=`) goes to stderr.

## Layout

| Module | Role |
|---|---|
| `clock.py` | `SimClock`: fixed integer-millisecond steps, with optional real-time pacing |
| `scenario.py` | Strict YAML scenario model: unknown keys and rates that are not a whole number of steps are errors |
| `robot.py` | Unicycle kinematics, waypoint following with a proportional heading controller, return-to-dock and charging, first-order thermal model |
| `events.py` | Envelopes for `robot.telemetry.received` and `robot.heartbeat.received`, with one per-robot sequence counter; canonical JSON |
| `ids.py` | Seeded UUIDv7, exact Unix milliseconds, and RFC 3339 timestamps with millisecond precision |
| `sinks.py` | The `TelemetrySink` port, plus `InMemorySink` (with a digest) and `JsonLinesSink` |
| `engine.py` | The step loop: robots in scenario order, failure windows `[start, end)`, network drops |

## Determinism

The same scenario and seed always produce the same bytes. `tests/test_engine.py` keeps the SHA-256 of a 180 s golden run. CI checks it on Linux, and it was recorded on Windows. These rules make that hold:
- Time comes only from `SimClock`.
- All randomness comes from NumPy PCG64 generators seeded by `(seed, robot_index)`.
- The iteration order is fixed.
- Floats are rounded to fixed precision.
- JSON keys are sorted.

If you change a model on purpose, update `GOLDEN_SHA256` in the same PR and give the reason in the PR description.

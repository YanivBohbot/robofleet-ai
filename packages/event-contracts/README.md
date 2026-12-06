# @robofleet/event-contracts

> **Status:** schemas and fixtures **implemented** (Phase 0). Contract tests in **both** languages **implemented** (Phase 1, slice 2a): Jest + Ajv 2020 strict, and pytest + jsonschema, run in CI on every PR. Codegen is **proposed** (P1-04).

These are the language-independent contracts for every Kafka event in RoboFleet AI. They are the **single source of truth**, and NestJS (TypeScript) and Python both consume them. See [ADR-0004](../../docs/architecture/adr/0004-kafka-topics-and-event-envelope.md) and [ADR-0005](../../docs/architecture/adr/0005-json-schema-contracts-and-codegen.md).

## Layout

```
schemas/
  common.v1.schema.json        shared value types (Uuid, Timestamp, RobotId, Pose2D, Twist2D, enums)
  envelope.v1.schema.json      versioned event envelope
  events/<event_type>.v1.schema.json   envelope + payload for one event type
examples/
  valid/<event_type>[--case].json      must validate
  invalid/<event_type>--<reason>.json  must be rejected
gen/                           (Phase 1, gitignored) generated TS types + Pydantic models
```

The prefix of a fixture's file name, up to `--`, picks the schema it is validated against.

## Rules

1. **JSON Schema draft 2020-12.** `$id`s live under `https://robofleet.example/schemas/` (the `.example` TLD is reserved and never resolves; it only works as an identifier). `$ref`s are relative.
2. **Tolerant reader.** Schemas do not set `additionalProperties: false`, so consumers ignore unknown fields. Producers avoid typos by using the *generated* types.
3. **Versioning.** An additive change (a new optional field or a new enum value consumers can ignore) bumps the MINOR version (`1.0` → `1.1`) in the same file. A breaking change creates `<event_type>.v2.schema.json` and, if needed, a new topic suffix with a dual-publish period. Event schemas accept only their own MAJOR version (`^1[.][0-9]+$`).
4. **Units and frames.** SI units, with the unit as a field-name suffix (`_m`, `_mps`, `_rad`, `_c`, `_v`, `_ms`). Poses follow ROS REP-103 in the `map` frame (REP-105).
5. **Faulted sensors.** A sensor value is `null` when that sensor is faulted, and the sensor's name appears in `sensor_faults`. Consumers must never read `null` as zero.
6. **Every schema change comes with fixtures.** Add at least one valid fixture and one invalid fixture.

## Event coverage

| Event type | Schema | Topic |
|---|---|---|
| robot.telemetry.received | ✅ v1 | robot.telemetry.v1 |
| robot.heartbeat.received | ✅ v1 | robot.telemetry.v1 |
| robot.registered | ✅ v1 | robot.lifecycle.v1 |
| robot.connected | ✅ v1 | robot.lifecycle.v1 |
| robot.disconnected | ✅ v1 | robot.lifecycle.v1 |
| robot.status.changed | ✅ v1 | robot.lifecycle.v1 |
| robot.anomaly.detected, alert.triggered | Proposed (Phase 4) | ops.alerts.v1 |
| incident.created, incident.resolved | Proposed (Phase 4) | ops.incidents.v1 |
| mission.* (6) | Proposed (Phase 4) | mission.events.v1 |
| command.* (5) | Proposed (Phase 4) | control.commands.v1 |

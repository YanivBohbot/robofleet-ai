# @robofleet/event-contracts

> **Status:** schemas and fixtures **implemented** (Phase 0). Contract tests in **both** languages **implemented** (slice 2a): Jest + Ajv 2020 strict, and pytest + jsonschema. Codegen **implemented** (P1-04): TS types and Pydantic v2 models are generated, committed, tested against every fixture, and checked for drift in CI. The `live:v1` read-model contract is **implemented**.

These are the language-independent contracts for every Kafka event in RoboFleet AI. They are the **single source of truth**, and NestJS (TypeScript) and Python both consume them. See [ADR-0004](../../docs/architecture/adr/0004-kafka-topics-and-event-envelope.md) and [ADR-0005](../../docs/architecture/adr/0005-json-schema-contracts-and-codegen.md).

## Layout

```
schemas/
  common.v1.schema.json        shared value types (Uuid, Timestamp, RobotId, Pose2D, Twist2D, enums)
  envelope.v1.schema.json      versioned event envelope
  events/<event_type>.v1.schema.json   envelope + payload for one event type
  read-models/live.v1.schema.json      Redis hash live:v1:robot:{id} (HGETALL result)
  robot-channel/<message>.v1.schema.json   WebSocket messages between the backend and the robots (ADR-0026, ADR-0027)
examples/
  valid/<event_type>[--case].json      must validate
  invalid/<event_type>--<reason>.json  must be rejected
  read-models/{valid,invalid}/live.v1--<case>.json
  robot-channel/{valid,invalid}/<message>.v1--<case>.json
scripts/generate.mts           the generator (pnpm gen)
gen/                           GENERATED, committed, never edited by hand
  ts/index.ts                  root types: RobotTelemetryReceived, ..., LiveRobotStateV1, RobotCommandV1, ...
  python/robofleet_contracts/  Pydantic v2 models (events/, read_models/, robot_channel/)
```

The prefix of a fixture's file name, up to `--`, picks the schema it is validated against.

## Codegen

After any schema change, run `pnpm --filter @robofleet/event-contracts gen` and commit `gen/` with the schema. CI regenerates from scratch and fails if anything differs, including a file left over from a deleted schema.

- **TypeScript** (`json-schema-to-typescript`): `additionalProperties: false` at generation time, so a misspelt field is a compile error for producers. The schemas themselves stay tolerant (rule 2). Import with `import type { RobotTelemetryReceived } from '@robofleet/event-contracts'`.
- **Python** (`datamodel-code-generator`, run through uv): Pydantic v2 with **strict scalar types**. Without them Pydantic coerces `"1842"` to an integer and `"false"` to a boolean, which the schemas reject: three invalid fixtures pass a lax model (measured). Timestamps stay strings so the RFC 3339 UTC pattern is enforced. Validate bytes with `Model.model_validate_json(...)`. The models are not a Python package yet; the first Python service makes them one.
- Both outputs are formatted by tools pinned in the lockfiles and written with LF line endings, so Windows and Linux produce the same bytes.

**Known differences between validators** (none affects a fixture):
- Calendar validity (e.g. 30 February) is checked only by Ajv's `date-time` format. jsonschema and Pydantic check the Timestamp **pattern**, which rejects malformed dates but not impossible days. Python consumers that parse the timestamp get the error at that point.
- Pydantic rejects `1842.0` for an integer field (strict int), while JSON Schema accepts it. Our producers never write one: JSON.stringify and Python's `json` write integers as `1842`.
- Pydantic accepts an explicit `null` for an optional field that the schema does not mark nullable. Absent and `null` mean the same (unknown) to a consumer. Producers must omit the field: TS types forbid `null` there, and Python producers must not dump `None` for optional fields.

## Rules

1. **JSON Schema draft 2020-12.** `$id`s live under `https://robofleet.example/schemas/` (the `.example` TLD is reserved and never resolves; it only works as an identifier). `$ref`s are relative.
2. **Tolerant reader.** Schemas do not set `additionalProperties: false`, so consumers ignore unknown fields. Producers avoid typos by using the *generated* types.
3. **Versioning.** An additive change (a new optional field or a new enum value consumers can ignore) bumps the MINOR version (`1.0` → `1.1`) in the same file. A breaking change creates `<event_type>.v2.schema.json` and, if needed, a new topic suffix with a dual-publish period. Event schemas accept only their own MAJOR version (`^1[.][0-9]+$`).
4. **Units and frames.** SI units, with the unit as a field-name suffix (`_m`, `_mps`, `_rad`, `_c`, `_v`, `_ms`). Poses follow ROS REP-103 in the `map` frame (REP-105).
5. **Faulted sensors.** A sensor value is `null` when that sensor is faulted, and the sensor's name appears in `sensor_faults`. Consumers must never read `null` as zero.
6. **Every schema change comes with fixtures.** Add at least one valid fixture and one invalid fixture.
7. **One sequence counter per robot and boot.** Telemetry and heartbeat share `payload.sequence`: it increases strictly across both event types within one producer boot. Since 1.1 they also carry an optional `payload.boot_epoch`, greater after every producer restart (absent = 0). Consumers order a robot's events by `(boot_epoch, sequence)`, so the `live:v1` guard (write only if newer) stays correct when a restarted producer starts its counter at 0 again ([ADR-0018](../../docs/architecture/adr/0018-producer-boot-epoch.md)).
8. **Patterns are portable.** Every `pattern` runs on three regex engines (JS `u` mode, Python `re`, Rust `regex` in pydantic-core): use `[0-9]` instead of `\d`, anchor with `^…$`, and never use lookarounds or backreferences.

## Robot channel messages

Not Kafka events: these travel on the WebSocket between the backend and the robots, as `{ "event": ..., "data": ... }`.

| WebSocket event | Schema | Direction | Used by |
|---|---|---|---|
| `command` | `command.v1` | backend to robot | Implemented. The types `START_MANUAL` and `END_MANUAL` and the optional `session_id` (ADR-0027) are read by the simulator; the backend does not send them yet |
| `command_result` | `command.result.v1` | robot to backend | Implemented |
| `hello` | `hello.v1` | robot to backend | Implemented |
| `mission_finished` | `mission.finished.v1` | robot to backend | Implemented |
| `drive` | `drive.v1` | backend to robot | Simulator implemented, backend proposed (ADR-0027) |
| `driving_state` | `driving.state.v1` | robot to backend | Simulator implemented, backend proposed (ADR-0027) |

## Event coverage

| Event type | Schema | Topic |
|---|---|---|
| robot.telemetry.received | ✅ v1 (1.1: `boot_epoch`) | robot.telemetry.v1 |
| robot.heartbeat.received | ✅ v1 (1.1: `boot_epoch`) | robot.telemetry.v1 |
| robot.registered | ✅ v1 | robot.lifecycle.v1 |
| robot.connected | ✅ v1 | robot.lifecycle.v1 |
| robot.disconnected | ✅ v1 | robot.lifecycle.v1 |
| robot.status.changed | ✅ v1 | robot.lifecycle.v1 |
| robot.anomaly.detected, alert.triggered | Proposed (Phase 4) | ops.alerts.v1 |
| incident.created, incident.resolved | Proposed (Phase 4) | ops.incidents.v1 |
| mission.* (6) | Proposed (Phase 4) | mission.events.v1 |
| command.* (5) | Proposed (Phase 4) | control.commands.v1 |

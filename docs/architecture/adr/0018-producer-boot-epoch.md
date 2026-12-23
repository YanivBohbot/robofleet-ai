# ADR-0018: Producer boot epoch and an (epoch, sequence) guard for the live state

- **Status:** Accepted (owner decision, 2026-12-14; backlog P2-09)
- **Date:** 2026-12-14
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** done on branch `fix/simulator-restart-live-state` (2026-12-14):
  - contract 1.1 with its fixtures and `gen/`;
  - the simulator;
  - the telemetry worker's Lua script, unit-tested and tested with Testcontainers;
  - the backend `live:v1` reader mirror.
- **Related:** [ADR-0004](0004-kafka-topics-and-event-envelope.md) (envelope, keys), [ADR-0005](0005-json-schema-contracts-and-codegen.md) (MINOR versioning), [ADR-0006](0006-at-least-once-idempotent-consumers.md) (idempotent consumers), [ADR-0007](0007-data-ownership-and-stores.md) (`live:*` single writer)

## Context and problem

Telemetry and heartbeats carry `payload.sequence`, one counter per robot shared by both event types (contract rule 7). The telemetry worker writes the Redis hash `live:v1:robot:{id}` only when the incoming sequence is greater than the stored `last_sequence`. This sequence guard makes at-least-once delivery harmless: a redelivered or out-of-order record can never roll the live state back (ADR-0006).

The counter lives in the producer's memory, so it **restarts at 0** on every simulator run. A real robot can do the same on a reboot. After a restart the guard refuses every event until the new counter passes the stored `last_sequence`, which takes roughly as long as the previous run lasted. Meanwhile the live state is frozen and the dashboard shows an old snapshot (backlog P2-09, found in the P1-10 review). `pnpm demo` worked around it by deleting the `live:v1:*` keys before each start.

Two details of this repository matter:
- The simulator's `occurred_at` is `scenario.epoch + simulated time`. The scenario epoch is fixed (`2026-01-01T08:00:00Z` in `warehouse-1.yaml`), so a restarted run **replays the same event times**. Event time therefore cannot tell a restart from a replay, and it can even go backwards across a restart.
- The worker's `live:v1:last_seen` sorted set is written with `ZADD GT`, so it would stay frozen for the same reason.

## Decision

1. **Contract (MINOR, 1.0 → 1.1).** `robot.telemetry.received` and `robot.heartbeat.received` get an optional `payload.boot_epoch`:
   - an integer from 0 to 2^53 - 1 (exact in JavaScript, Python and Lua strings);
   - opaque to consumers, with one rule only: **it is greater after every producer restart**;
   - an event without it (a 1.0 producer) **counts as epoch 0**.

   Old events still validate, and the generated models give `None`, which the worker reads as 0.
2. **Order.** A robot's events are ordered by the pair `(boot_epoch, sequence)`, compared lexicographically. The sequence is strictly increasing **within one boot epoch** and may restart at 0 when the epoch grows.
3. **Read model.** `live:v1` gets an optional `last_boot_epoch` (canonical decimal string), written next to `last_sequence` by the same Lua script. A hash written before this change has no such field and is read as `"0"`.
4. **Guard (Lua, atomic).** The script reads `last_boot_epoch`, then:
   - **newer epoch:** apply. Verdict `new_epoch`: the worker logs `newer producer boot epoch` at INFO, once per restart and robot.
   - **older epoch:** refuse. Verdict `old_epoch`: the worker logs `event refused: older producer boot epoch` at INFO. The outcome is `stale`, and the offset is committed like any other terminal outcome.
   - **same epoch:** the unchanged sequence guard. The `stale sequence with a newer event time` hint stays for producers that reset their counter without a boot epoch.

   Epochs are compared like sequences, as canonical decimal strings: longer is greater, then byte by byte.
5. **Last-seen index.** Within one epoch, a heartbeat still does `ZADD GT`. A newer epoch drops the previous epoch's score first:
   - a heartbeat sets the new score with a plain `ZADD`;
   - a telemetry event removes the score with `ZREM`, so the next heartbeat of the new epoch sets it.

   The key types are still checked before any write.
6. **Epoch source in the simulator.** The Unix time in **milliseconds at which the Kafka-mode run starts**:
   - It is read once, at the edge (`kafka_mode.run_kafka_mode`), and injected into `Simulation` and `EventFactory`. It is producer identity, like `producer.instance_id`, not simulation state, so the rule "no wall clock in the simulation logic" holds.
   - `--boot-epoch N` overrides it, for example to replay a run on purpose.
   - Stdout runs and `Simulation(...)` without the argument leave the field out, so a run stays a pure function of the scenario and the golden hash stays reproducible.
   - The producer declares `schema_version` `"1.1"` in every case.

## Alternatives

| Option | Why not |
|---|---|
| **Delete the `live:v1` keys when the simulator starts** (the demo workaround) | A producer would write the read model, which breaks the single-writer rule (constraint 4, ADR-0007). It also does nothing for a real robot that reboots on its own, and a backlog of old records consumed after the reset still rewrites stale data |
| **Guard on event time (`occurred_at`) instead of the sequence** | Clock skew and equal timestamps make it ambiguous. Here it is plain wrong: the simulator replays the same event times on each run, so a restart looks like a replay. Ordering by event time is the job of the liveness logic (ADR-0012), not of the idempotency guard |
| **Reset the guard when a stale sequence comes with a newer event time** (a heuristic on today's INFO log) | It cannot tell a restart from a delayed redelivery of the previous boot whose event time happens to be newer. It also never fires for this simulator (see Context) |
| **Kafka partition offsets as the order** | Offsets order records within one partition and one topic only. They change on a topic re-creation or repartition, and say nothing to a reader of the hash. The contract should carry the producer's own order |
| **A persisted boot counter in the simulator** (a file incremented at each start) | Strictly monotonic and immune to clock steps, but the simulator would need writable state and a path, and two checkouts would share or fight over it. The contract allows it, though: `boot_epoch` is opaque, and a real robot would use exactly this (a counter in flash). Only the simulator's choice is the wall clock |
| **Kafka's idempotent-producer epoch** | Internal to the broker and the client. It is not visible in the record, and it changes for reasons unrelated to a robot restart |
| **A MAJOR v2 schema with a required epoch** | Needs a new topic suffix and a dual-publish period (contract rule 3). An optional field with "absent = 0" keeps every 1.0 producer and record valid |

## Consequences

**Pros**
- A restarted simulator, or a rebooted robot that sends a boot epoch, updates the live state at the first event. The demo no longer needs its key reset for this.
- Replays from an earlier boot are still refused, so ADR-0006's idempotency holds across restarts.
- Backward compatible: 1.0 events validate and compare as epoch 0. Hashes written before the change carry no epoch, so the first epoch'd event wins at once, which also unfreezes a running stack on upgrade.

**Cons**
- One more field in two payloads and in the hash. The backend's hand-written `live:v1` validator has to mirror it (its drift test enforces that).
- Once a robot has sent a boot epoch, events from that robot **without** one (epoch 0) are refused for good. That only happens if a producer is downgraded to a 1.0 build. To recover, delete the robot's hash **and** its `live:v1:last_seen` member (`DEL live:v1:robot:<id>`, `ZREM live:v1:last_seen <id>`). A fresh hash takes the `ZADD GT` path, so a stale high score would otherwise stay.
- `boot_epoch` is opaque, so a consumer cannot turn it into a time. The simulator's value happens to be a Unix time in ms, but the field has no `_ms` suffix on purpose (it may be a counter).

**Risks**
- **Wall clock going backwards between two runs** (an NTP step, a manual change) gives the new run a smaller epoch, and its events are refused until the clock passes the old value. Mitigation: `--boot-epoch` with a larger value, or delete the robot's hash and `last_seen` member as above. A real robot should use a persisted boot counter.
- **A buggy or hostile producer sending a huge `boot_epoch`** locks out its later boots until that value is passed. The schema caps it at 2^53 - 1. Payloads are untrusted (security architecture). Robot authentication and per-robot producer ACLs are Phase 5 and Phase 8 work.
- **Two live producers for the same robot** (two simulators with the same scenario) would fight: the later start wins and the other one's events are refused. That is the intended behaviour, since one producer per robot is the model, but it can be surprising in a demo.
- Two restarts within the same millisecond would get the same epoch. That is not a realistic case for a process that registers robots over HTTP before it publishes.

## Acceptance criteria

- Restarting the simulator mid-run updates the live state at once: Testcontainers test `test_a_restarted_producer_updates_the_live_state_at_once_and_old_replays_are_refused` (Kafka → worker → Redis).
- An old-epoch replay is still refused, and the hash is unchanged (same test, plus the Lua script tests).
- Events and hashes without an epoch still work. A missing epoch counts as 0: `test_lua_script_reads_a_missing_boot_epoch_as_epoch_zero`.
- Contract fixtures (valid and invalid) and `gen/` are updated. The simulator golden hash is updated, and the only byte change is `schema_version` `"1.1"`.

## Note (2026-12-22): the boot epoch also seeds the event ids

The simulator's `event_id` was seeded from `(seed, robot_index)` only, and its UUIDv7 time field is `occurred_at`, which repeats on every run (see Context). So every run, whatever its boot epoch, produced the same `event_id`s, against the envelope's uniqueness rule and the coming `event_id` dedupe. When a boot epoch is set, the id stream is now seeded from `(seed, robot_index, boot_epoch)`; the time field still carries `occurred_at`. Runs without a boot epoch, including the golden run, keep their bytes. Branch `fix/simulator-unique-event-ids`; tests in `robotics/python-simulator/tests/test_engine.py`.

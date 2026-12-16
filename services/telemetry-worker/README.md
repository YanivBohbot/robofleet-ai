# Telemetry worker (`services/telemetry-worker`)

> **Status:** Implemented in Phase 1 (backlog P1-10). Phase 2 hardening is **Proposed**: MongoDB history, `dedupe:v1:{event_id}`, the DLQ, STALE/OFFLINE liveness, backpressure.

The worker consumes `robot.telemetry.v1` (consumer group `telemetry-ingest`) and keeps the Redis read model `live:v1` up to date. It is the **only writer** of `live:v1:*` (ADR-0007). The backend reads those keys and never writes them. The worker has no HTTP server.

## What it does

For each record, in partition order:

1. **Decode and check the envelope.** The record must be a JSON object. An `event_type` it does not handle is *ignored*. A `schema_version` MAJOR other than `1` is *invalid*; any MINOR of MAJOR 1 is accepted.
2. **Validate** with the generated Pydantic models (`robofleet-event-contracts`), from the raw bytes, like the contract tests. `aggregate_id` must equal `payload.robot_id`.
3. **Map to a hash update** (domain layer, pure):

   | Field | Telemetry | Heartbeat |
   |---|---|---|
   | `x_m`, `y_m`, `yaw_rad` | from `pose`. `pose: null` deletes them | unchanged |
   | `battery_percentage` | from `battery.percentage`. `null` deletes it | unchanged |
   | `charging` | `"true"` / `"false"` | unchanged |
   | `temperature_c` | `null` (faulted sensor) deletes it | unchanged |
   | `operational_status` | if present | if present |
   | `mission_id`, `mission_progress_percent` | if `mission` is present. `mission: null` deletes both | unchanged |
   | `connectivity` | unchanged (telemetry's `payload.connectivity` is link quality, not liveness) | `ONLINE` |
   | `last_seen_at`, `last_sequence`, `last_boot_epoch`, `updated_at` | event time, `payload.sequence`, `payload.boot_epoch` (`0` when absent), worker clock | same |
   | ZSET `live:v1:last_seen` | only on a newer boot epoch: `ZREM` (the old epoch's score goes) | score = `occurred_at` in epoch ms (`ZADD GT` within one boot epoch, plain `ZADD` on a newer one) |

   - **A `null` value is unknown**, so the field is deleted with `HDEL`. It is never written as an empty string.
   - **An optional field the event leaves out is not reported**, so the field keeps its value. For example, a heartbeat never erases the pose.
   - **Numbers** use Python's shortest round-trip form (`12.4`, `1.2e-05`, `42.0`). A NaN or infinite value makes the record invalid.
4. **Write atomically** with one Lua script (`redis_store.py`), in this order:
   1. Check the key types, and fail before any write if one is wrong (`WRONGTYPE`).
   2. Read `last_boot_epoch` (absent: `0`) and `last_sequence`, and compare the pair `(boot_epoch, sequence)` with them (**(epoch, sequence) guard**, [ADR-0018](../../docs/architecture/adr/0018-producer-boot-epoch.md)). Both parts are compared byte by byte as decimal strings, which stays exact past 2^53 and does not depend on the locale.
      - newer boot epoch: applied (the producer restarted and its sequence is back at 0). Logged once at INFO: `newer producer boot epoch: producer restart, sequence restarts`;
      - older boot epoch: refused, outcome `stale`. Logged at INFO: `event refused: older producer boot epoch than the stored one`;
      - same boot epoch: applied only if the sequence is greater (the sequence guard).
   3. `live:v1:last_seen`: within one boot epoch a heartbeat does `ZADD GT`. A newer boot epoch drops the old score first (plain `ZADD` for a heartbeat, `ZREM` for telemetry), because a restarted simulator replays its scenario clock and its event times can be older.
   4. `HSET` `last_sequence` and `last_boot_epoch` (the very values just compared) with the other fields, then `HDEL`.

   Telemetry and heartbeats share one per-robot counter within a boot epoch. A replayed or older event is a no-op (outcome `stale`). An event without a `boot_epoch` (a schema 1.0 producer) counts as epoch 0. When such an event is refused by the sequence and is *newer in event time* than the stored `last_seen_at`, the worker logs `stale sequence with a newer event time in the same boot epoch: producer counter reset?` at INFO: a producer that resets its counter without a boot epoch.
5. **Commit the offset** only after that write succeeded. Commits run every `TELEMETRY_COMMIT_EVERY_RECORDS` records or `TELEMETRY_COMMIT_INTERVAL_MS` (also checked inside a batch), plus on shutdown and when partitions are revoked.
   - The worker tracks the partitions it owns, through the assign, revoke and lost callbacks. It skips records of any other partition and never commits for them.
   - **Batch deadline** (150 s, half of `max.poll.interval.ms`): if a batch is still running past it (Redis struggling), the worker seeks each partition back to its first unhandled record and returns to `consume()`. Nothing is skipped, and the group does not evict the worker.

### Errors (ADR-0006)

| Case | Classification | What happens |
|---|---|---|
| Not JSON, wrong MAJOR, schema-invalid, non-finite number, `aggregate_id` mismatch | non-retryable | Logged with the error (the payload is never logged; the error text is capped at 1,000 characters), **skipped**, offset committed |
| Unknown `event_type` | ignored | Skipped, offset committed |
| Redis unreachable, timeout, `READONLY`, `OOM` | retryable | Retried with exponential backoff (0.2 s, doubling, capped at 5 s, 8 attempts: about 16 s of waiting). The record is never skipped. When the budget runs out, the worker exits with code 1. Its offset was not committed, so the restarted worker processes it again |
| Any other Redis error (`WRONGTYPE`, script error), or an unexpected exception while handling a record | **poison record** (non-retryable) | Logged at ERROR (`poison record: halting the worker`, with topic, partition, offset and the capped error, never the payload). The worker commits what was written before it, then exits with **code 3**. It is not skipped: skipping would hide a bug. **Phase 2 routes these records to the DLQ** instead of halting |
| Offset commit fails | not fatal | Logged; the offsets stay pending and go with the next commit |
| Kafka broker down | not fatal | librdkafka reconnects by itself and the worker keeps waiting (logged as `kafka client error`). There is no time limit |
| Fatal Kafka client error (librdkafka says it cannot recover) | fatal | Exit code 1 |

Delivery is **at-least-once**. After a crash, the records written since the last commit come back, and the (epoch, sequence) guard turns them into no-ops. This is not exactly-once processing.

## Run

Needs `pnpm infra:up` (Kafka, Redis) and a root `.env` (copy `.env.example`).

```bash
uv run --env-file .env robofleet-telemetry-worker
```

Logs are JSON lines on stderr. Each line has `correlation_id`: the event's own while a record is processed, otherwise the worker's run id. To stop the worker, send SIGTERM or SIGINT, or press Ctrl+C or Ctrl+Break on Windows. It finishes the current record, commits, closes the consumer and Redis, removes the health file and exits with code 0.

Exit codes:
- `0`: clean stop.
- `1`: Redis unreachable at startup, or for longer than the retry budget; or a fatal Kafka client error.
- `2`: configuration error. The message names the variable, never its value.
- `3`: poison record.


### Container image (Kubernetes step K1, ADR-0021)

```bash
docker build -f services/telemetry-worker/Dockerfile -t robofleet/telemetry-worker:dev .   # from the repository root
```

The image holds only a virtual environment (this package, the contracts and their locked dependencies) and runs as uid 10001. The entry point is `robofleet-telemetry-worker`; configuration comes from the environment. `docker stop` sends SIGTERM, so the clean stop above applies (exit code 0).

## Configuration (environment only, see `.env.example`)

| Variable | Default | Meaning |
|---|---|---|
| `KAFKA_BOOTSTRAP_SERVERS` | `127.0.0.1:9092` | Broker. Use 127.0.0.1, never localhost (ADR-0013) |
| `TELEMETRY_GROUP_ID` | `telemetry-ingest` | Consumer group |
| `REDIS_URL` | `redis://127.0.0.1:6379` | Must not contain credentials (refused) |
| `REDIS_PASSWORD` | none | Sent apart from the URL |
| `WORKER_HEALTH_FILE` | `<temp dir>/robofleet-telemetry-worker.health` | Health heartbeat file |
| `TELEMETRY_COMMIT_EVERY_RECORDS` | `100` | Commit batch size (1–10,000) |
| `TELEMETRY_COMMIT_INTERVAL_MS` | `1000` | Commit interval (10–60,000) |

An empty value counts as unset.

## Health

While the loop is healthy, the worker rewrites `WORKER_HEALTH_FILE` with the current UTC time at most every 5 s. It stops writing it while it waits out a Redis outage, and deletes it at shutdown. A container healthcheck (P1-12b) can check the file's age.

## Layout

- `domain.py`: event to `LiveUpdate` mapping and the number and timestamp encoding. Pure.
- `application.py`:
  - `RecordProcessor`, which returns an outcome: applied, stale, invalid or ignored;
  - `TelemetryWorker`, the consume loop with the retry, commit and revoke rules;
  - the ports.
- Adapters:
  - `redis_store.py`: the Lua script, with redis-py's own retry turned off so the worker's backoff is the only retry layer;
  - `kafka_consumer.py`: `AIOConsumer`, explicit synchronous commits, coroutine rebalance callbacks;
  - `health.py`;
  - `shutdown.py`.
- `config.py` (pydantic-settings), `logs.py`, `__main__.py`.

## Tests

```bash
uv run pytest services/telemetry-worker/tests                 # unit + contract
uv run pytest -m integration -k telemetry                     # Kafka 4.4.0 + Redis 8.12 (Docker)
```

The integration suite checks:
- the Lua script against a real Redis: sequences beyond 2^53, `ZADD GT`, wrong key types refused before any write, and the "stale but newer event time" result;
- a wrong password;
- that events land in the hash and the offsets are committed;
- that an older sequence replayed later changes nothing;
- that a restarted worker resumes from the committed offset;
- that uncommitted records are redelivered and come back `stale`;
- a second group member joining mid-stream (2 partitions, both members in one event loop): no deadlock; the first member's revoke commit equals exactly what it wrote; each record is processed once;
- the real process stopped by SIGTERM (Linux) or CTRL_BREAK_EVENT (Windows): it exits 0 and commits.

## Phase 1 limitations (documented on purpose)

- **No DLQ.** An invalid record is only logged, then skipped. A poison record halts the worker with exit code 3. `dlq.telemetry-ingest` comes in Phase 2.
- **A producer that resets its sequence WITHOUT a boot epoch** (a schema 1.0 producer) still freezes its robot's live state until the counter passes the stored `last_sequence`; the worker only logs it (INFO). Producers on schema 1.1 send `boot_epoch`, and a restart is followed at once (backlog P2-09, fixed 2026-12-14, ADR-0018). A robot that sent a boot epoch once and then sends none is refused for good (epoch 0 is older). To recover, `DEL live:v1:robot:<id>` **and** `ZREM live:v1:last_seen <id>`: a fresh hash takes the `ZADD GT` path, so an old high score would otherwise stay.
- **No `dedupe:v1:{event_id}` key yet.** The sequence guard alone makes replays harmless for the live hash. Dedupe matters once MongoDB history is written (Phase 2).
- **Connectivity is only ever set to `ONLINE`,** on a heartbeat. STALE and OFFLINE detection (the liveness monitor) is Phase 2. Live keys have no TTL yet.
- **No backpressure** (`pause`/`resume`). The Redis write is the only side effect, and it is fast. Pause/resume arrives with the MongoDB batch writer in Phase 2.
- **Single Redis node.** `live:v1:robot:{id}` and `live:v1:last_seen` do not share a hash slot, so the script would need hash tags before any move to Redis Cluster.
- **Partition assignment uses librdkafka's default (eager) strategy.** Cooperative-sticky is not configured.

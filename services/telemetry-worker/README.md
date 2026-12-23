# Telemetry worker (`services/telemetry-worker`)

> **Status:** Implemented in Phase 1 (backlog P1-10). Phase 2: the MongoDB history **store** (step H1, `robofleet-telemetry-worker-db`) and the **batched history writes** (step H2) are **Implemented** (2026-12-17); **dedupe by `event_id`** (step H3, `dedupe:v1:{robot_id}:{event_id}`) and the **DLQ, error classification and jittered backoff** (step H4, `dlq.telemetry-ingest`) are **Implemented** (2026-12-22). Still **Proposed**: the DLQ replay CLI (H8), STALE/OFFLINE liveness (H5), backpressure.

The worker consumes `robot.telemetry.v1` (consumer group `telemetry-ingest`), writes every valid event to its MongoDB history (`telemetry.samples`) and keeps the Redis read model `live:v1` up to date. It is the **only writer** of `live:v1:*` and of the `telemetry` database (ADR-0007). The backend reads the live keys and never writes them. The worker has no HTTP server.

## What it does

**The poll batch is the write batch** (Phase 2 step H2). `consume()` returns up to `TELEMETRY_BATCH_MAX_RECORDS` (500) records, or what arrived within `TELEMETRY_BATCH_MAX_WAIT_MS` (200 ms). Per batch, in this order:

1. **prepare** every record of an owned partition (steps 1 to 3 below, plus its history document); invalid and ignored records end here (an invalid one keeps its reason for the DLQ);
1b. **dedupe** (step H3): one pipelined `GET dedupe:v1:{robot_id}:{event_id}` (the event_id lower-cased) per distinct mark of the batch. The mark holds the event's **digest** (32 hex characters of SHA-256 over robot_id, boot_epoch, sequence and occurred_at, `domain.event_digest`). A record whose digest equals the stored one was done by an earlier delivery, and a later copy within the batch with the same digest repeats the first one (the first copy wins): both become **`duplicate`**, with no document and no live write. A different digest is an **id collision** (another producer reused the id): logged as `event_id collision` with topic, partition and offset only, counted as `records_id_collision`, and processed normally (the mark keeps its first writer). A mark of another type answers `WRONGTYPE` for its key alone and reads as *not done*: the record goes on, and the Lua script refuses it (`WRONGTYPE`: the record goes to the DLQ, step H4, like the other wrong-type keys). `EXISTS` was not used: it is 1 for a key of any type, so a wrong-type key would silently drop the record. Scoping the key to the robot and storing the digest come from the security review (S1): with a global key holding `1`, any producer could suppress another robot's genuine events by sending their (predictable) ids first. Across partitions (the same event sent with another key), a copy can be committed as `duplicate` while the first copy is still uncommitted: nothing is lost, the first copy's own offset is redelivered if it fails;
2. **one `insert_many(ordered=False)`** of all the batch's documents into `telemetry.samples` (step 4 below). A document MongoDB rejects for good makes its record **`rejected`**: it goes to the DLQ and gets no live write;
2b. **one DLQ send** (step H4) of the batch's invalid and rejected records, waiting for every delivery report (see [DLQ](#dlq-phase-2-step-h4));
3. **the Redis live write**, record by record, in partition order (step 5 below). A write Redis refuses because of this record's keys (`WRONGTYPE`, or a reply outside the script's protocol) sends that record to the DLQ at once (`rejected`); a refusal of every write (`NOPERM`, a Lua runtime error) halts the worker (exit 1);
4. each record's offset becomes **pending**, then is committed on the usual cadence (step 6 below).

**Commit invariant:** an offset is committed only when every side effect of its record is durable: its document is in MongoDB (journaled) **and** its live write is done, **or** its DLQ delivery is confirmed (`acks=all`). A record whose document was stored but whose live write did not happen (stop during a Redis backoff, batch deadline rewind, halt, lost partition) is redelivered and stored again: a **duplicate document, never a gap**. A `duplicate` record is handled in the same offset-order loop, so its offset becomes pending only after every record before it is done.

**Why the dedupe mark is set last** (by the live-write script, after the MongoDB insert, on every verdict, the refused `stale` and `old_epoch` ones included, since their document was written): a mark set before the insert, followed by a crash, would make the redelivery a "duplicate" and lose its document. Marking last leaves the opposite window, accepted by ADR-0006: a crash, stop, halt, deadline rewind or lost partition between the insert and the script leaves the document unmarked, and its redelivery writes it again. **Residual duplicate documents:** that window; a replay later than `TELEMETRY_DEDUPE_TTL_S` (default 15 min); any replay after a Redis restart (Redis keeps no data, ADR-0007); and the replay (H8) of a record whose live write was refused (its document was stored before the refusal). Invalid, ignored and rejected records are neither checked nor marked.

**Producer prerequisite:** dedupe assumes every event has its own `event_id`. The simulator seeds its ids with its boot epoch since PR #55, so a restarted simulator no longer repeats the previous run's ids (which this step would otherwise have dropped as duplicates for the whole TTL).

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
4. **History document** (`domain.history_document`, pure): `{ ingested_at, occurred_at, event_id, event_type, meta: { robot_id, schema_version }, sequence, boot_epoch, ...measurements }`.
   - `ingested_at` is the worker's clock, the time-series time field (the TTL counts from it, decision D3); `occurred_at` is a BSON date, for the `{ meta.robot_id, occurred_at }` index.
   - Telemetry: the measurements as fixed top-level names (`x_m, y_m, yaw_rad, linear_x_mps, angular_z_radps, acceleration_mps2, battery_percentage, charging, battery_voltage_v, temperature_c, cpu_percent, memory_percent, network_latency_ms, link_quality_percent, transport, operational_status, mission_id, mission_progress_percent`; `null` = unknown) and the arrays `motors`, `joint_states`, `error_codes`, `sensor_faults`. No key is ever taken from the payload.
   - Heartbeat: no measurements, so a gap in the history stays visible.
   - Invalid (the record is skipped like any invalid one, its live write included): a sequence beyond a BSON int64 (2^63 - 1; the schema allows any non-negative integer, so such an event was applied to the live state before H2), or a NaN or infinite number anywhere in the document.
   - No `meta.site_id`: the telemetry contract carries none.
5. **Write atomically** with one Lua script (`redis_store.py`), in this order:
   1. Check the key types (the robot hash, `dedupe:v1:{robot_id}:{event_id}` must be a string or absent, and the ZSET when it is touched), and fail before any write if one is wrong (`WRONGTYPE`).
   2. Read `last_boot_epoch` (absent: `0`) and `last_sequence`, and compare the pair `(boot_epoch, sequence)` with them (**(epoch, sequence) guard**, [ADR-0018](../../docs/architecture/adr/0018-producer-boot-epoch.md)). Both parts are compared byte by byte as decimal strings, which stays exact past 2^53 and does not depend on the locale.
      - newer boot epoch: applied (the producer restarted and its sequence is back at 0). Logged once at INFO: `newer producer boot epoch: producer restart, sequence restarts`;
      - older boot epoch: refused, outcome `stale`. Logged at INFO: `event refused: older producer boot epoch than the stored one`;
      - same boot epoch: applied only if the sequence is greater (the sequence guard).
   3. `live:v1:last_seen`: within one boot epoch a heartbeat does `ZADD GT`. A newer boot epoch drops the old score first (plain `ZADD` for a heartbeat, `ZREM` for telemetry), because a restarted simulator replays its scenario clock and its event times can be older.
   4. `HSET` `last_sequence` and `last_boot_epoch` (the very values just compared) with the other fields, then `HDEL`.
   5. `SET dedupe:v1:{robot_id}:{event_id} <digest> NX EX <TELEMETRY_DEDUPE_TTL_S>` on every verdict (step H3), in the same atomic script. `NX`: a retried call after a lost reply keeps the first TTL.

   Telemetry and heartbeats share one per-robot counter within a boot epoch. A replayed or older event is a no-op (outcome `stale`). An event without a `boot_epoch` (a schema 1.0 producer) counts as epoch 0. When such an event is refused by the sequence and is *newer in event time* than the stored `last_seen_at`, the worker logs `stale sequence with a newer event time in the same boot epoch: producer counter reset?` at INFO: a producer that resets its counter without a boot epoch.
6. **Commit the offset** only after both writes succeeded. Commits run every `TELEMETRY_COMMIT_EVERY_RECORDS` records or `TELEMETRY_COMMIT_INTERVAL_MS` (also checked inside a batch), plus on shutdown and when partitions are revoked.
   - The worker tracks the partitions it owns, through the assign, revoke and lost callbacks. It skips records of any other partition and never commits for them.
   - **Batch deadline** (150 s, half of `max.poll.interval.ms`): if a batch is still running past it (Redis struggling), the worker seeks each partition back to its first unhandled record and returns to `consume()`. Nothing is skipped, and the group does not evict the worker.

### Errors (ADR-0006)

| Case | Classification | What happens |
|---|---|---|
| Larger than `TELEMETRY_MAX_RECORD_BYTES` (checked before any parsing), empty, not JSON, not an object, wrong MAJOR, schema-invalid, non-finite number, `aggregate_id` mismatch, a history document BSON cannot encode (an integer beyond int64, a string that is not valid UTF-8) or whose encoded size is above the same cap | non-retryable, caused by the record | Logged as `invalid record` with the error (the payload is never logged; the error text is capped at 1,000 characters; an oversized record by its size only, an encoding error by its class only), **sent to the DLQ** (`error.class=invalid_record`), offset committed once the DLQ confirms it. Each document is BSON-encoded once in `prepare`, so such a record is its own fault and never fails the batch's insert |
| Unknown `event_type` | ignored | Skipped, offset committed |
| `event_id` already marked done, or repeated within the batch (step H3) | `duplicate` | Skipped before MongoDB (no document, no live write), counted (`records_duplicate`), offset committed in order |
| The dedupe pre-check: Redis unreachable, timeout, `READONLY`, `OOM`, `BUSY`, `LOADING`, `MASTERDOWN`, `CLUSTERDOWN`, `TRYAGAIN` | retryable | Same backoff and budget, before anything of the batch is written; then exit code 1. A stop during its backoff leaves the batch unwritten and uncommitted. A refusal of the whole check (e.g. `NOPERM`) is fatal: exit 1 |
| Redis unreachable, timeout, or a server that cannot serve right now: `READONLY`, `OOM`, `BUSY` (a script running), `LOADING`, `MASTERDOWN`, `CLUSTERDOWN`, `TRYAGAIN` | retryable | Retried with exponential backoff (0.2 s, doubling, plus up to 50 % jitter (H4), capped at 5 s, 8 attempts: at most about 19 s of waiting). **Never the DLQ** (decision D4). The record is never skipped. When the budget runs out, the worker exits with code 1. Its offset was not committed, so the restarted worker processes it again |
| MongoDB unreachable, timeout, "not primary", shutdown codes, write concern error, **any per-document error code not in the permanent list below** (or none) | retryable | The batch's insert is retried with the same backoff and budget (5 s client timeouts, no driver retry). After a **partial** bulk failure only the failed documents are sent again (a retried document keeps its first `_id`). When the budget runs out: exit code 1, nothing of the batch committed, **never the DLQ** (decision D4: an outage is not the record's fault). A stop request ends the backoff at once, and the batch is left uncommitted |
| A document MongoDB rejects for good: only codes 2 `BadValue` (e.g. no valid time field), 121 `DocumentValidationFailure`, 10334 `BSONObjectTooLarge` (`PERMANENT_DOCUMENT_CODES`, checked against `error_codes.yml` r8.0.4) | non-retryable, `rejected` | The retryable failures of the batch are retried first; then the record is **sent to the DLQ** (`history_document_rejected`, message `history document rejected (code N)`, never the document) and gets **no live write** (so no dedupe mark: a replay after the fix stores it). Code 11000 (duplicate key) counts as stored |
| MongoDB refuses the login or the action (codes 18, 13), or any other refusal of the whole call | fatal | Exit code 1, no retry, nothing of the batch committed. The message has the error class and code only: PyMongo's own error text carries the full server reply, which can hold the documents |
| Redis `WRONGTYPE` (a wrong-type `dedupe:v1:*` key included) or a reply outside the script's protocol | non-retryable, `rejected` | Logged at ERROR (`live write rejected: record goes to the DLQ`, with topic, partition, offset and the capped error, never the payload), then **sent to the DLQ** (`live_write_rejected`; the header carries the Redis error code only, e.g. `live-state store rejected the write: WRONGTYPE`, never the reply, which names keys). The script refuses before any write, so the record is not marked done. **A wrong-type robot key sends every later record of that robot to the DLQ** until the key is fixed; replay them with H8 |
| Any other Redis error reply: `NOPERM` (the worker's user lacks a right), `ERR Error running script` (a Lua bug), `NOSCRIPT`, an unknown code (security review S1 of H4) | fatal | Exit code 1 at once, after committing what came before; never the DLQ, or a broken environment would drain the whole stream into it (decision D4). The message has the error class and code only |
| An unexpected exception while applying a record (a bug) | fatal | Logged at ERROR with its class only; the worker commits what came before and exits with code 1. Never dead-lettered: a bug would otherwise empty the whole stream into the DLQ |
| The DLQ cannot be written (no delivery report within 5 s, a broker error, the topic missing) | retryable | Same backoff and budget; only the letters not confirmed are sent again. When the budget runs out: exit 1 **without committing** that record's offset (nor anything after it in its partition). A fatal producer error (e.g. fenced) exits 1 at once |
| Offset commit fails | not fatal | Logged; the offsets stay pending and go with the next commit |
| Kafka broker down | not fatal | librdkafka reconnects by itself and the worker keeps waiting (logged as `kafka client error`). There is no time limit |
| Fatal Kafka client error (librdkafka says it cannot recover) | fatal | Exit code 1 |

Delivery is **at-least-once**. After a crash, the records written since the last commit come back: dedupe drops the ones marked done, and the (epoch, sequence) guard turns any other replay into a no-op for the live state. This is not exactly-once processing.

## Run

Needs `pnpm infra:up` (Kafka, Redis, MongoDB), a root `.env` (copy `.env.example`) and the history store setup below, run once (otherwise the worker's start-up check fails with exit code 1).

```bash
uv run --env-file .env robofleet-telemetry-worker-db   # once (idempotent)
uv run --env-file .env robofleet-telemetry-worker
```

At start the worker pings Redis and MongoDB (the MongoDB ping logs in as `telemetry_writer`, so a wrong password fails here). **It does not check that `samples` is a time-series collection:** that needs `listCollections`, which the insert-only writer does not have, and the role is not widened for it. The setup command is the shape check (see its "implicit creation" limit below).

Logs are JSON lines on stderr. Each line has `correlation_id`: the event's own while a record is processed, otherwise the worker's run id. To stop the worker, send SIGTERM or SIGINT, or press Ctrl+C or Ctrl+Break on Windows. A stop that arrives while `consume()` waits leaves the batch untouched. One that arrives after the batch's insert lets the batch go on with its Redis writes (about a millisecond each, so this avoids duplicate documents on redelivery) for **at most 10 s** (`WorkerOptions.stop_finish_budget_s`); a store backoff in progress ends at once instead. What is left is not committed and is redelivered (duplicate documents, never a gap). Then the worker commits, closes the consumer, Redis and MongoDB, removes the health file and exits with code 0. Worst case: 10 s + one store call in flight (5 s timeout) + the commit and the closes, inside Kubernetes' 30 s grace period, even with a Redis that answers slowly.

Exit codes:
- `0`: clean stop.
- `1`: Redis or MongoDB unreachable at startup, or for longer than the retry budget; MongoDB refusing the writer (wrong password, missing user, missing right); the DLQ topic missing at startup, or the DLQ not writable for longer than the retry budget; an unexpected error (logged with its class only, never its text); or a fatal Kafka client error.
- `2`: configuration error, `TELEMETRY_MONGO_WRITER_PASSWORD` missing included. The message names the variable, never its value.
- Exit code `3` (poison record) **no longer exists** since step H4: such a record goes to the DLQ and the worker carries on.

### DLQ (Phase 2 step H4)

Invalid records and records a store refuses for good go to **`dlq.telemetry-ingest`** (`TELEMETRY_DLQ_TOPIC`), created by `pnpm infra:up` (compose `kafka-init`: 1 partition, 14 days **and** 512 MiB (`retention.bytes`, 64 MiB segments: a flood of bad records deletes the oldest letters early rather than filling Kafka's disk), `cleanup.policy=delete`, `max.message.bytes=1100000`) and checked by `smoke.sh`. `--if-not-exists` does not change a topic that already exists: on a stack created before these settings, delete the topic (or `pnpm infra:down` and up again) before `smoke.sh`. The worker checks at startup that the topic exists (auto-creation is off) and exits 1 if not. An **outage never goes to the DLQ** (decision D4, [ADR-0006 amendment](../../docs/architecture/adr/0006-at-least-once-idempotent-consumers.md)): the worker retries, then halts, and nothing is committed past the failure.

- **Producer** (`dlq_producer.py`): the classic `confluent_kafka.Producer` (ADR-0013, finding 1), `acks=all`, idempotence on, `linger.ms=0`, `message.timeout.ms=5000`, `compression.type=zstd`. `produce()` only enqueues, so it runs on the event loop; callbacks are served by `poll(0)` (never a blocking poll on the loop): every 5 ms while a send waits for its delivery reports, and every 0.5 s by a background task between sends, so a fatal producer error is noticed while nothing is dead-lettered. At shutdown that task is cancelled, then `flush()` runs in a worker thread (at most 5 s). The invalid and rejected records of one batch go in **one** send: their deliveries are awaited together.
- **The DLQ record:** the original key and the **original value bytes, unchanged** (a replay keeps its `event_id`), the original headers, then `error.class` (`invalid_record`, `history_document_rejected`, `live_write_rejected`), `error.message` (the worker's own reason, at most 512 printable ASCII characters, never the payload or a server reply), `original.topic`, `original.partition`, `original.offset`, `failed_at` (UTC, milliseconds) and `consumer.group`. An original header that reuses one of these names (or a stub header below) is dropped, so it cannot be planted. Headers the consumer cannot read (a name that is not UTF-8) are dropped and flagged with `original.headers.dropped=true`, instead of crashing the poll loop (security review N1).
- **Stub letters (security review S2):** the consumer's size limit is on fetched bytes, which can be compressed, so a record can decompress to more than the DLQ takes. When key + value + headers exceed about 1.08 MB, or `produce()` or the broker refuses the letter with `MSG_SIZE_TOO_LARGE`, it is sent again at once as a **stub**: no value, no original headers, the key only up to 1,024 bytes, `original.truncated=true`, `original.value.bytes` (and `original.key.bytes` when the key is dropped), `error.message` ending with `[original too large for the DLQ: stub]`. The original bytes stay only in the input topic until its retention ends; without the stub, the record would halt the worker on every restart. Contract: [asyncapi.yaml](../../docs/contracts/asyncapi.yaml) (`DeadLetter`); the values are not schema-validated, on purpose.
- **Commit invariant:** a dead-lettered record's offset becomes pending only after its delivery report.
- **At-least-once into the DLQ:** a record dead-lettered but not committed yet (crash, halt, stop, deadline rewind) is dead-lettered again on redelivery. DLQ readers dedupe on `original.topic`/`original.partition`/`original.offset`.
- **No dedupe mark for a dead-lettered record:** a mark means "document stored and live write done", and a DLQ'd record has neither (an invalid one has no trustworthy `event_id` at all). A replay after the fix (H8) is then processed once; a second replay within the TTL is a `duplicate`. Marking it would make the first replay a "duplicate" and lose it. Cost: a record refused by the live write already had its document stored, so its replay adds one duplicate document.
- **Deadline:** a live write refused after the batch deadline rewinds the rest of the batch instead of starting a DLQ send, so one record's live-store retries plus DLQ retries never add up past the liveness budget (the record is refused again on redelivery and dead-lettered then).
- **Logs:** one `record sent to the DLQ` line per confirmed delivery (INFO: topic, partition, offset, `error_class`), `DLQ unavailable, retrying` (WARNING) during a DLQ outage.


### History store setup (Phase 2 step H1)

A one-off, idempotent command creates the worker's MongoDB store. Run it once after `pnpm infra:up` (the compose `mongo` service), and again whenever you like: a re-run changes nothing.

```bash
uv run --env-file .env robofleet-telemetry-worker-db
```

It logs in as an administrator (`TELEMETRY_MONGO_ADMIN_URL`, the compose root account) and:

1. creates the time-series collection `telemetry.samples` if it is missing: `timeField: ingested_at`, `metaField: meta`, `granularity: seconds`, `expireAfterSeconds: TELEMETRY_HISTORY_TTL_S` (30 days). If the collection exists, only its TTL is realigned (`collMod`). A `samples` collection of another shape (not time-series, another time or meta field, another granularity) cannot be converted in place: the command stops with exit code 1 and changes nothing.
   - **Why `ingested_at` and not `occurred_at`** (decision D3 of the [Phase 2 plan](../../docs/roadmap/phase-2-plan.md)): MongoDB's TTL counts from the time field. The simulator's clock starts on 2026-01-01, so a TTL on the event time would delete every simulated document within a minute. `occurred_at` stays a normal field.
2. creates the index `meta_robot_id_occurred_at` = `{ meta.robot_id: 1, occurred_at: -1 }` (a robot's history by event time). It is not unique: time-series collections do not support unique indexes, so dedupe stays in Redis (H3). MongoDB adds its own `{ meta: 1, ingested_at: 1 }` index to a new time-series collection.
3. creates the custom role `telemetry_samples_writer` in the `telemetry` database, or resets its privileges: `insert` on `telemetry.samples`, nothing else (no find, update, remove, drop, index or collection creation, no other collection or database). The time-series buckets need no privilege of their own (tested on 8.0.40).
4. creates the user `telemetry_writer` in the `telemetry` database, or resets its password and roles: that single role, SCRAM-SHA-256.

The order (collection, role, user) is deliberate: the writer never exists before the time-series collection. **Measured limit:** the `insert` action alone lets an insert into a *missing* `samples` create it as a plain collection (no TTL), and no privilege forbids that. If an administrator drops `samples` while the worker runs, the next run of this command sees the plain collection and stops (exit 1).

Exit codes: `0` done; `2` a variable is missing or invalid (named, never echoed); `1` MongoDB refused a step (only the error class is printed) or `samples` has another shape. The published example passwords of `.env.example` (`mongo-dev-only` in the admin URL, `telemetry-mongo-writer-dev-only`) are refused unless `TELEMETRY_ALLOW_DEV_SECRETS=true`. If your local `.env` publishes MongoDB on another port (`MONGO_HOST_PORT`, for example 27018), use that port in `TELEMETRY_MONGO_ADMIN_URL`.

In the kind cluster the Helm hook Job `telemetry-mongo-db` runs the same command (hook weight 40, after the fleet agent's MongoDB setup), with the worker image. **Rebuild and `kind load` the worker image before the next `helm upgrade`**: the command is new, and the hook runs before the upgrade.

| Variable | Default | Meaning |
|---|---|---|
| `TELEMETRY_MONGO_ADMIN_URL` | none (required) | An administrator's `mongodb://` URL (not `+srv`, not `localhost`, not `telemetry_writer`) |
| `TELEMETRY_MONGO_WRITER_PASSWORD` | none (required) | The password given to `telemetry_writer`, at least 12 characters |
| `TELEMETRY_HISTORY_TTL_S` | `2592000` | TTL of the samples in seconds (60 to 31,622,400) |
| `TELEMETRY_ALLOW_DEV_SECRETS` | `false` | `true` only on a dev machine: accept the published example passwords |

The running worker reads only `TELEMETRY_MONGO_WRITER_PASSWORD` of these (to log in as `telemetry_writer`), plus its own `TELEMETRY_MONGO_URL` (below).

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
| `TELEMETRY_BATCH_MAX_RECORDS` | `500` | Poll batch = write batch: most records per `consume()` (1–10,000) |
| `TELEMETRY_BATCH_MAX_WAIT_MS` | `200` | Longest wait for a batch (10–5,000); also how fast a stop request is noticed |
| `TELEMETRY_MAX_RECORD_BYTES` | `65536` | A record value, or its encoded history document, above this size is invalid (1,024–1,048,576) |
| `TELEMETRY_DEDUPE_TTL_S` | `900` | Lifetime of a `dedupe:v1:{robot_id}:{event_id}` mark (300–3,600 s). 300 s minimum: a redelivery after a rebalance comes within `max.poll.interval.ms` (300 s). 3,600 s maximum: at 15 events/s, 54,000 keys, about 10 MB at the measured ~185 bytes per key (`used_memory` growth over 10,000 marks), far inside Redis' 128 MB `noeviction` limit |
| `TELEMETRY_DLQ_TOPIC` | `dlq.telemetry-ingest` | The dead-letter topic (step H4). Must exist (checked at startup, exit 1). Must match `^dlq\.[A-Za-z0-9._-]+$` (security review N4): never the input topic (a loop) nor another business topic |
| `TELEMETRY_MONGO_URL` | `mongodb://127.0.0.1:27017` | The history store. `mongodb://` only, no credentials and no `auth*` or `*Password` option (refused), not `localhost`. Only its hosts are logged |
| `TELEMETRY_MONGO_WRITER_PASSWORD` | none (required) | `telemetry_writer`'s password, the one the setup command set |

An empty value counts as unset.

## Stats

Every 60 s the worker logs one `worker stats` line with its counters since start: `records_applied`, `records_stale`, `records_invalid`, `records_ignored`, `records_duplicate` (step H3), `records_rejected` (step H4: a store refused one of its writes for good), `history_documents`, `records_id_collision` (step H3: records that reused a marked event_id with other content, processed anyway) and `records_dlq` (step H4: DLQ deliveries confirmed; invalid + rejected, a record dead-lettered again after a restart counting again). The `worker stopped` line carries the same fields. A Prometheus metric waits for Phase 8.

## Health

While the loop is healthy, the worker rewrites `WORKER_HEALTH_FILE` with the current UTC time at most every 5 s. It stops writing it while it waits out a Redis, MongoDB or DLQ outage (at worst about 217 s: the 150 s batch deadline, which includes the insert's and the batch's DLQ retries, plus one retry chain, the DLQ's being the longest at about 67 s with the jitter), and deletes it at shutdown. A container healthcheck (P1-12b) can check the file's age.

## Layout

- `domain.py`: event to `LiveUpdate` mapping, the history document, and the number and timestamp encoding. Pure.
- `application.py`:
  - `RecordProcessor`: `prepare` (decode, validate, map) and `apply` (the live write), which returns an outcome: applied, stale, invalid, ignored, duplicate or rejected;
  - `TelemetryWorker`, the consume loop: one dedupe pre-check, one history insert and one DLQ send per batch, then the live writes, with the retry (`retry_delay`, jittered), commit and revoke rules;
  - the ports.
- Adapters:
  - `redis_store.py`: the Lua script (live write and dedupe mark) and the pipelined `TYPE` pre-check, with redis-py's own retry turned off so the worker's backoff is the only retry layer;
  - `mongo_store.py`: `AsyncMongoClient` as `telemetry_writer`, `insert_many(ordered=False)`, the error classification (driver retries off, `j: true`);
  - `kafka_consumer.py`: `AIOConsumer`, explicit synchronous commits, coroutine rebalance callbacks; keeps each record's key and headers for the DLQ;
  - `dlq_producer.py` (step H4): the classic `Producer` for `dlq.telemetry-ingest`, the DLQ header contract, delivery reports served by `poll(0)`;
  - `health.py`;
  - `shutdown.py`.
- `config.py` (pydantic-settings), `logs.py`, `__main__.py`.
- `mongo_setup.py`: the `robofleet-telemetry-worker-db` setup command (sync `pymongo`, run once as an administrator; never imported by the running worker).

## Tests

```bash
uv run pytest services/telemetry-worker/tests                 # unit + contract
uv run pytest -m integration -k telemetry                     # Kafka 4.4.0 + Redis 8.12 + MongoDB 8.0.40 (Docker)
```

The history store setup (`test_telemetry_mongo_setup_integration.py`, `mongo:8.0.40 --noscripting`) checks: `samples` is time-series (`ingested_at`, `meta`, `seconds`) with a 2,592,000 s TTL and the robot history index; a second run changes nothing (options, indexes, the role's privileges, the user's roles); a new TTL is applied in place; a new password replaces the old one; `telemetry_writer` can `insert_many` into `telemetry.samples` and gets "unauthorized" (code 13) for find, update, delete, drop, create_index, create_collection, another collection, and on `fleet_agent`, `admin` and any other database; after a drop, a writer insert re-creates a plain `samples` that the next setup run refuses (exit 1); a `samples` collection of another shape stops the command (exit 1) and is left as it was.

The integration suite checks:
- the Lua script against a real Redis: sequences beyond 2^53, `ZADD GT`, wrong key types refused before any write, and the "stale but newer event time" result;
- a wrong password;
- that events land in the history (N valid events, N documents, with the expected shape and an `ingested_at` from the worker's clock) and in the hash, and the offsets are committed;
- a MongoDB outage (the container stopped mid-run, then started): during it, no live write and no commit past the last stored batch; after it, every record committed and every `event_id` in the history (duplicates allowed, no gap);
- the real process stopped by SIGTERM / CTRL_BREAK_EVENT in the middle of a 3,000-record backlog (500-record batches): exit 0, and every record below each committed offset has its document;
- a wrong `TELEMETRY_MONGO_WRITER_PASSWORD`: exit 1, the password never printed;
- that an older sequence replayed later changes nothing;
- that a restarted worker resumes from the committed offset;
- that uncommitted records are redelivered and dropped as `duplicate` (no new document, no live change);
- **step H3:** replaying the same 31 records by seeking the group back to offset 0: no new document, no live change (hashes and ZSET), `duplicate` = 31, committed again, every mark holding its digest with a TTL; one `event_id` reused by another robot and by the same robot with other content: all written, one `records_id_collision`; copies of one `event_id` in one run are written once; a wrong-type dedupe key sends the record to the DLQ (`live_write_rejected`, committed, the key untouched); the script marks the event on the `applied`, `stale` and `old_epoch` verdicts with the configured TTL and refuses a wrong-type mark before any write; a full Redis (`maxmemory` 1 byte, `noeviction`) answers `OOM`, which stays `StoreUnavailableError` (retryable) with nothing written; the memory of one mark (`MEMORY USAGE` 123 bytes; `used_memory` growth over 10,000 marks, about 185 bytes each);
- a second group member joining mid-stream (2 partitions, both members in one event loop): no deadlock; the first member's revoke commit equals exactly what it wrote; each record is processed once;
- the real process stopped by SIGTERM (Linux) or CTRL_BREAK_EVENT (Windows): it exits 0 and commits (and stored its document).

- a real partial bulk failure on the time-series collection: a document without its time field fails alone (its index, non-retryable), the others are stored.
- **step H4 (DLQ):** each of the 15 invalid contract fixtures of the two handled event types, sent between two valid records on one partition, lands in the DLQ in order with its exact bytes, its key, its original header first, then the seven DLQ headers (`original.offset` the fixture's offset, `failed_at` recent, `consumer.group` set, the robot id never in `error.message`), and every valid record is applied, stored and committed (`robot.disconnected--unknown-reason` is an event type the worker ignores, so it is not part of it); a wrong-type robot hash gives a `live_write_rejected` DLQ record with only the error code in the message, the key untouched, the next record applied, all committed; a DLQ that cannot be written (the topic does not exist, auto-creation off, 1 s delivery timeout, 2 attempts) halts the worker (`WorkerFatalError`) with the committed offset still at the poisoned record and the record after it not applied; 1,000 poison records followed by one valid record: all 1,000 in the DLQ in order, the valid one applied, 1,001 committed; a gzip record that decompresses to 3 MB goes to the DLQ as a stub (no value, its size in `original.value.bytes`, original headers dropped, key kept) and the next record is applied, both committed.

The unit tests (`test_worker_history.py`) check the commit invariant with fakes at the moment of every commit, on each path: a history outage retried, a lasting outage, a partial failure, a rejected document, a stop during a backoff, a stop after the insert, a stop before it, the 10 s finish budget after a stop (a slow Redis), a deadline rewind, a revoke and a lost partition. `test_worker_dedupe.py` checks dedupe with fakes: a replayed batch, in-batch copies (first wins), the mark on a stale record, invalid records neither checked nor marked, a dedupe outage retried, a lasting one (exit 1, nothing written), a stop during its backoff, a duplicate after an undelivered dead letter never committed, the stats line, mark-last (a stop between the insert and the live write: no mark, nothing committed; the redelivery is written again, one duplicate document, never a gap), and the scope and digest of security review S1 (another robot's mark never suppresses an event; a reused id with other content is a counted collision, processed, in Redis and within a batch; upper- and lower-case copies of an id share one mark). `test_worker_dlq.py` (step H4) checks with fakes, the commit invariant asserted at every commit (each committed record is dead-lettered or has its document and live write): every kind of invalid record dead-lettered with its reason and never the payload; an unknown event type still ignored and a duplicate still skipped (neither dead-lettered); one DLQ call for a batch's 1,000 invalid records; a live write rejected (DLQ, no mark, the next record applied) and a document rejected (DLQ, no live write, no mark); an unexpected store exception halts (exit 1), never the DLQ; a store that refuses every write (`StoreFatalError`, e.g. NOPERM) halts with only what came before committed, never the DLQ; a transient DLQ failure retried, only the undelivered letters re-sent; a lasting one halts with nothing committed at or past the poisoned offset (both for a batch's invalid record and for a rejected live write); a stop during a DLQ backoff commits nothing; the `records_dlq` counter; `retry_delay` (200 ms doubling, jitter up to 50 %, cap 5 s); and a rejection past the batch deadline rewinds instead of starting a DLQ chain. `test_worker_dlq_producer.py` checks the header contract (names, order, values, the original headers kept, planted DLQ header names dropped, the message capped and printable ASCII), and the producer with a fake `Producer`: `acks=all`, idempotence, `message.timeout.ms`; the original key and bytes produced; a failed or missing delivery report, a refused `produce()` and a full local queue; a fatal error; `flush()` in a worker thread; the startup topic check; stub letters (a value over the limit, huge headers or key, a `MSG_SIZE_TOO_LARGE` from `produce()` or from the delivery report, a stub that still fails); zstd; the `original.headers.dropped` flag and the reserved stub header names. `test_worker_adapters.py` also checks the Redis error mapping (WRONGTYPE: rejected; BUSY, MASTERDOWN, CLUSTERDOWN, TRYAGAIN, LOADING: retryable; NOPERM, a Lua runtime error, NOSCRIPT, an unknown code: fatal, without the reply text) and unreadable headers dropped and flagged.

## Phase 1 limitations (documented on purpose)

- **The DLQ has no replay tool yet** (step H8) and no monitoring beyond the `records_dlq` counter and the logs (an alert on the DLQ's growth is Phase 8). A record larger than the DLQ topic's `max.message.bytes` (1,100,000) would halt the worker on every restart; the source topic's default limit (1 MiB) keeps every consumed record below it.
- **A producer that resets its sequence WITHOUT a boot epoch** (a schema 1.0 producer) still freezes its robot's live state until the counter passes the stored `last_sequence`; the worker only logs it (INFO). Producers on schema 1.1 send `boot_epoch`, and a restart is followed at once (backlog P2-09, fixed 2026-12-14, ADR-0018). A robot that sent a boot epoch once and then sends none is refused for good (epoch 0 is older). To recover, `DEL live:v1:robot:<id>` **and** `ZREM live:v1:last_seen <id>`: a fresh hash takes the `ZADD GT` path, so an old high score would otherwise stay.
- **Residual duplicate documents** (step H3 is not exactly-once): a crash, stop, halt, deadline rewind or lost partition between the MongoDB insert and the live-write script; a replay later than `TELEMETRY_DEDUPE_TTL_S`; any replay after a Redis restart. At the L2 target (10k events/s) a 900 s TTL would need about 9 M keys and would not fit in 128 MB (a Phase 8 note).
- **Same-robot spoofing stays possible** (security review S1, residual): Kafka has no authentication or ACLs (Phase 8), so a producer can send a robot's own event, with its exact content, before the real one. The digest then matches and the genuine copy is dropped as a duplicate. Scoping and the digest only stop cross-robot suppression and silent drops of different content. Only Kafka SASL and ACLs (Phase 8) close it ([security-architecture.md](../../docs/architecture/security-architecture.md)).
- **Marks are a way to fill Redis** (security review S2): each forged event with a fresh id adds one mark for the TTL. About 800 forged events/s (at the measured ~185 bytes per mark) would fill the 128 MB `maxmemory` at a 900 s TTL. Redis then answers `OOM` to every write: the worker retries, halts (exit 1) and restarts in a loop, rewriting the uncommitted batch's documents each time (duplicates, never a gap); it recovers by itself once the marks expire. Mitigations: an alert on Redis `used_memory` and per-producer quotas, both Phase 8.
- **Connectivity is only ever set to `ONLINE`,** on a heartbeat. STALE and OFFLINE detection (the liveness monitor) is Phase 2. Live keys have no TTL yet.
- **No backpressure** (`pause`/`resume`). The batch is written before the next poll, so memory is bounded by one batch; a slow store shows as consumer lag (pause/resume is the optional step H9).
- **The writes are sequential:** MongoDB, then Redis, then the next poll. Simple and bounded, at the cost of throughput (not measured; Phase 8).
- **The worker's memory with the MongoDB client and 500-record batches was not re-measured** (the chart's 256Mi limit is unchanged). The librdkafka pre-fetch queue is bounded at 16 MiB (`queued.max.messages.kbytes` 16384, `fetch.max.bytes` 16 MiB, instead of the 64 MiB and 50 MiB defaults), but that bound is on **fetched** bytes, which may be compressed: compressed records can take much more memory once decompressed. `TELEMETRY_MAX_RECORD_BYTES` only makes such a record invalid after it is in memory (security review N3).
- **The contract has no `maxItems` on its arrays** (`motors`, `joint_states`, `error_codes`, `sensor_faults`): the size cap is the only bound on them. Adding `maxItems` is a contract change (follow-up, not done).
- **Single Redis node.** `live:v1:robot:{id}` and `live:v1:last_seen` do not share a hash slot, so the script would need hash tags before any move to Redis Cluster.
- **Partition assignment uses librdkafka's default (eager) strategy.** Cooperative-sticky is not configured.

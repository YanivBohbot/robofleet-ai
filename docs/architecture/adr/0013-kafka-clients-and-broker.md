# ADR-0013: Kafka broker and client libraries

- **Status:** Accepted (2026-12-06). Client choice **confirmed by the Phase 1 spike** on 2026-12-06 (results below).
- **Date:** 2026-12-06
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 1

## Context and problem
Client quality decides the reliability features we rely on: the idempotent producer, cooperative rebalancing, pause/resume and graceful close. This applies in both languages, on Windows (host dev) and on Linux (containers and CI).

## Decision (candidates, verified against official docs and package registries in a Phase 1 spike)
- **Broker:** Apache Kafka 4.x in **KRaft** mode (no ZooKeeper; 4.0 removed it), single node locally (`apache/kafka` image), with RF 1 locally and RF 3 as the documented target. The JVM heap is capped at about 512 MB.
- **Node:** `@confluentinc/kafka-javascript` (librdkafka-based, with a KafkaJS-compatible API). KafkaJS, used by `@nestjs/microservices`, has had little maintenance since 2023. KafkaJS is the fallback if prebuilt binaries are missing for Windows/Node 24.
- **Python:** `confluent-kafka` (librdkafka; check asyncio support and Python 3.12 wheels), with `aiokafka` as the alternative.

## Alternatives
- **Redpanda:** Kafka-API compatible, lighter on RAM, no JVM. A fallback if memory is tight, but the brief names Apache Kafka.
- **KafkaJS everywhere in Node:** pure JS and easy installs, but maintenance risk.

## Consequences
- **Pros:** librdkafka is the most battle-tested client and has consistent semantics across both languages.
- **Cons:** native binaries can be painful on Windows.
- **Risks:** missing prebuilds. The spike settles it on day 1 of Phase 1.

## Acceptance criteria
The spike produces and consumes with idempotence, pause/resume, manual commits and graceful close, in **both** languages, on the Windows host **and** in a Linux container. The results are recorded in this ADR, and the status changes to Accepted.

## Spike results (2026-12-06, measured)

Setup:
- Broker: `apache/kafka:4.3.2`, single-node KRaft, heap capped at 512 MB. It used **277 MiB** of RAM when idle. (The spike ran on 4.3.2. Compose moved to 4.4.0 on 2026-12-07 through Dependabot PR #3, and the CI smoke test passed.)
- Python: `confluent-kafka` 2.16.2 on Python 3.12.7.
- Node: `@confluentinc/kafka-javascript` 1.11.1 on Node 24.14.0 (ABI 137).
- Both clients bundle librdkafka 2.16.0.
- The spike code was throwaway, run outside the repository.

| Check | Python, Windows host | Python, Linux container | Node, Windows host |
|---|---|---|---|
| Install without a compiler | ✅ `cp312 win_amd64` wheel | ✅ manylinux wheel | ✅ prebuilt `node-v137-win32-x64` binary |
| Idempotent producer, `acks=all` | ✅ | ✅ | ✅ (sequential `send` ≈ 16 ms each) |
| Uncommitted records redelivered (at-least-once) | ✅ 120/120 | n/a | ✅ 60/60 |
| Committed records not redelivered | ✅ | n/a | ✅ |
| Pause stops delivery, resume restarts it | ✅ 0 during pause, 50 after resume | n/a | ✅ 0 during pause, 60 after resume |
| Graceful close / disconnect | ✅ | ✅ | ✅ |

**Gap:** the Node client was not run inside a Linux container. The backend first uses Kafka in Phase 2, and that check moves into Linux CI then.

### Findings that change the implementation

1. **Python producer: the classic `Producer`, not `AIOProducer`.** Measured delivery latency:

   | Producer | p50 | Notes |
   |---|---|---|
   | `Producer` | 15.6 ms | |
   | `AIOProducer`, default `buffer_timeout=1.0` | 2,041 ms | |
   | `AIOProducer`, `batch_size=1` | ≈ 108 ms | |

   `Producer.produce()` doesn't block, so the simulator calls it from asyncio and serves delivery callbacks with a periodic `poll(0)`. In a burst, `AIOProducer` reached about 11.8k msg/s, so throughput is not the issue; latency is.
2. **Python consumer: `AIOConsumer` is acceptable.** It wraps the classic consumer in a thread pool and serializes calls, and adds no measurable latency over the sync `Consumer`. Its `pause`, `resume` and `commit` work, so the telemetry worker uses it.
3. **Advertise `127.0.0.1`, not `localhost`, on Windows.** `localhost` resolves to `::1` first, while the port is published on `127.0.0.1` only. librdkafka then loses about 2 s on each connection attempt. The host listener is therefore `PLAINTEXT_HOST://127.0.0.1:9092`, and clients bootstrap to `127.0.0.1:9092`.
4. **The broker container needs `hostname`** equal to the name in `KAFKA_ADVERTISED_LISTENERS` and the controller quorum. Without it, controller registration fails. The official compose example sets it.
5. **Git Bash rewrites container paths** (`/opt/kafka/...`). Topic creation runs inside a one-shot `kafka-init` container, not from host scripts.
6. **Node client: a throwing handler means the message is re-read.** When `eachMessage` throws, the client seeks back and redelivers the message, so a poison message loops forever. Phase 2's DLQ and the non-retryable error classification must handle this explicitly.
7. **Latency baseline, not tuned.** Produce-to-consume on this laptop measured **p50 61–82 ms, p95 322–402 ms, max ≈ 530–600 ms**. That held from the Windows host and from a Linux container, with the sync and the async consumer, and with commit on or off.
   - Kafka's own Java end-to-end tool on the same broker measured **p50 3 ms**, so the broker is not the bottleneck.
   - The cause is in the client configuration and was not identified within the spike's time box.
   - This is **not** a Phase 1 blocker. It must be resolved before the Phase 3 freshness target (p95 < 500 ms browser-side) can be met.
8. **Testcontainers (Python 4.15.0) `KafkaContainer` does not run `apache/kafka`** (found in P1-09). Its KRaft mode rejects image tags below 7.0.0 and its start script sources `/etc/confluent/docker/*`, which only Confluent images ship. The Python integration tests therefore start `apache/kafka:4.4.0` (the compose image) through a generic `DockerContainer`, configured like compose: single-node KRaft, auto-create off, topic created through `AdminClient`.

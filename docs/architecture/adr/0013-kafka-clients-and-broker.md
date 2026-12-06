# ADR-0013: Kafka broker and client libraries

- **Status:** Accepted (2026-12-06); the client libraries are confirmed or revised by the Phase 1 spike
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

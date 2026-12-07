# ADR-0005: Contracts as JSON Schema with code generation for TS and Python

- **Status:** Accepted (2026-12-06)
- **Date:** 2026-12-06
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 0 (schemas, fixtures), Phase 1 (codegen + CI)

## Context and problem
NestJS and Python must agree on payloads. Hand-maintained duplicate types drift silently.

## Decision
- `packages/event-contracts/schemas` (JSON Schema draft 2020-12) is the **single source of truth**.
- Codegen produces TS types (candidate `json-schema-to-typescript`) and Pydantic v2 models (candidate `datamodel-code-generator`). Both are verified in Phase 1.
- Runtime validation uses ajv in TS and Pydantic in Python.
- **Contract tests:** shared `examples/valid` and `examples/invalid` fixtures are validated by **both** test suites.
- **Tolerant reader:** schemas allow unknown properties, so additive changes are forward-compatible.

## Alternatives
- **Avro + Confluent/Apicurio Schema Registry:** binary and with broker-side compatibility enforcement, but about 0.5 GB of extra infra, and less readable while learning.
- **Protobuf:** excellent for gRPC (likely for the Phase 4 robot channel), less readable on Kafka.
- **TS-first (zod) exported to JSON Schema:** makes Python a second-class consumer.

## Consequences
- **Pros:** no extra infra; human-readable messages; AsyncAPI references the same files.
- **Cons:** JSON is larger on the wire; compatibility is enforced by CI, not by the broker.
- **Risks:** generators may handle `oneOf`/`format` differently. Mitigated by keeping schemas simple and letting fixtures catch divergences.

## Acceptance criteria
The Phase 0 check validated 7 valid fixtures and rejected 8 invalid fixtures (done). In Phase 1, CI fails on stale generated code or on any fixture mismatch in either language. **Revisit** if the Phase 8 benchmarks show serialization is a bottleneck.

## Implementation notes (P1-04, 2026-12-07)
- **Generators confirmed:** `json-schema-to-typescript` 16.0.0 and `datamodel-code-generator` 0.108.0, driven by one script (`pnpm --filter @robofleet/event-contracts gen`). The output in `gen/` is committed (plan D3), and the CI `ts` job regenerates it from scratch and fails on any difference.
- **Strict Pydantic scalars (`--strict-types str int float bool`)**, a refinement of the plan's flag list. With Pydantic's default lax mode, `"1842"` passed as an integer and `"false"` as a boolean, so three invalid fixtures were accepted in Python while Ajv and jsonschema rejected them. Strict types restore agreement on every fixture.
- **Known residual differences** (listed in the package README): Pydantic accepts an explicit `null` on optional non-nullable fields; it rejects `1842.0` for an integer field, which JSON Schema accepts; calendar validity of dates is checked only by Ajv. None of them can come from our producers.
- **Read models are contracts too:** `read-models/live.v1.schema.json` covers the Redis `live:v1` hash (ADR-0007, exception A2).
- The plan placed the generator command at the root (`gen:contracts`). It lives in the contracts package instead, next to the schemas it reads.

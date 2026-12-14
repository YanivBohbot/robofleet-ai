# 05. Local deployment: `pnpm demo` on one machine

There are no app images yet. The infrastructure runs in Docker Compose (profile `infra`), and every app runs on the host through `pnpm` or `uv`, as in development. `pnpm demo` (`scripts/demo.mjs`) first starts the infrastructure, applies the migrations, seeds the users and creates the fleet agent's own schema. It then starts the backend and the telemetry worker, resets the Redis `live:v1:*` keys, and starts the fleet agent, the dashboard and the simulator. Every listener binds to `127.0.0.1`, never `0.0.0.0`. The only connection that leaves the machine is the fleet agent's outbound HTTPS call to Amazon Bedrock.

![Local deployment: host processes and Docker Compose](./05-deployment-local.svg)

Interactive viewer (download the HTML and open it in a browser; GitHub shows it as source): [05-deployment-local.html](./05-deployment-local.html)

```mermaid
flowchart TB
  subgraph HOST["Host: pnpm and uv, started by scripts/demo.mjs"]
    V["Vite dev server, React dashboard, 127.0.0.1:5173"]
    BE["NestJS backend, 127.0.0.1:3000"]
    AG["Fleet agent, 127.0.0.1:8100"]
    W["Telemetry worker, no listening port"]
    SIM["Simulator, no listening port"]
  end
  subgraph DOCKER["Docker Compose, profile infra"]
    K[("kafka, apache/kafka:4.4.0, 127.0.0.1:9092")]
    KI["kafka-init, one-shot topic creation"]
    PG[("postgres:18.7-alpine, 127.0.0.1:5432")]
    R[("redis:8.12.0-alpine, 127.0.0.1:6379")]
  end
  B["Browser"] -->|"127.0.0.1:5173"| V
  V -->|"/api"| BE
  V -->|"/assistant"| AG
  BE --> PG
  BE -->|read| R
  W -->|consume| K
  W -->|write| R
  SIM -->|produce| K
  KI -.->|"create robot.telemetry.v1"| K
  AG -->|GET| BE
  AG -.->|"outbound HTTPS"| BR["Amazon Bedrock, us-east-1"]
```

## Start order (`pnpm demo`)

1. `pnpm infra:up` (Kafka, kafka-init, PostgreSQL, Redis; waits until healthy and the topic exists), `db:migrate`, `db:seed`, then `robofleet-fleet-agent-db` (its schema and read-only role; skipped with a warning when its variables are missing).
2. Backend on 127.0.0.1:3000, waited on `/health/ready`.
3. Telemetry worker. The demo waits for it to consume the backlog of earlier runs, then deletes the `live:v1:*` keys (known limitation P2-09).
4. Fleet agent on 127.0.0.1:8100, waited on `/health`.
5. Dashboard (Vite) on 127.0.0.1:5173.
6. Simulator, `--sink kafka`, 24 simulated hours in real time.

Also drawn in [01-system-overview](./01-system-overview.md) but left out here for clarity: the simulator registers its robots with the backend, and the fleet agent reads PostgreSQL (`fleet_agent` schema, read-only role) and the Kafka topic (no consumer group).

## Status

| Element | Status |
|---|---|
| Compose profile `infra` (Kafka 4.4.0, kafka-init, PostgreSQL 18.7, Redis 8.12), apps on the host, `pnpm demo` | Implemented |
| Compose profile `app` (everything in containers) and `observability` (Prometheus, Grafana, ELK) | Proposed (system-design.md section 7). Neither exists in `compose.yaml` |
| MongoDB container | Proposed (Phase 2) |
| AWS deployment with Terraform | Proposed (Phase 8, needs cost approval) |
| Safety | No safety controller runs here. The Proposed one is simulated only, never certified |

## Source of truth

- [infrastructure/compose/compose.yaml](../../infrastructure/compose/compose.yaml), [package.json](../../package.json) (`infra:up`, `infra:down`, `demo`)
- [scripts/demo.mjs](../../scripts/demo.mjs)
- [apps/frontend/vite.config.ts](../../apps/frontend/vite.config.ts), [apps/backend/src/config/env.validation.ts](../../apps/backend/src/config/env.validation.ts), [apps/backend/src/main.ts](../../apps/backend/src/main.ts)
- [services/fleet-agent/src/robofleet_fleet_agent/main.py](../../services/fleet-agent/src/robofleet_fleet_agent/main.py), [config/settings.py](../../services/fleet-agent/src/robofleet_fleet_agent/config/settings.py), [models/bedrock.py](../../services/fleet-agent/src/robofleet_fleet_agent/models/bedrock.py)
- [services/telemetry-worker/src/robofleet_telemetry_worker/health.py](../../services/telemetry-worker/src/robofleet_telemetry_worker/health.py)
- [docs/architecture/system-design.md](../architecture/system-design.md) section 7

# 01. System overview

RoboFleet AI is a simulation-first fleet platform. A Python simulator plays five warehouse robots and publishes their telemetry to Kafka. A telemetry worker turns that stream into a live read model in Redis. A NestJS backend serves login, the robot registry (PostgreSQL) and the live state to a React dashboard. An AI fleet agent, built with Strands on Amazon Bedrock, answers questions from the dashboard's chat panel. It reads through the backend with the caller's token, from its own `fleet_agent` schema, and from the telemetry topic without a consumer group. It never controls a robot. Missions, manual driving and the emergency stop go from the dashboard to the backend, then to the simulator over a direct WebSocket channel that the simulator opens. The worker also keeps the telemetry history in MongoDB. The box tagged **Proposed** is designed in an ADR but not built.

![RoboFleet AI system overview](./01-system-overview.svg)

Interactive viewer (download the HTML and open it in a browser; GitHub shows it as source): [01-system-overview.html](./01-system-overview.html)

```mermaid
flowchart LR
  U["Users, 5 roles"] -->|browser| UI["React dashboard, Vite :5173"]
  UI -->|"/api + Bearer JWT, every 1 s"| BE["NestJS backend :3000"]
  UI -->|"/assistant"| AG["Fleet agent, Strands :8100"]
  SIM["Python simulator, 5 AMRs"] -->|"1. produce, key robot_id"| K[("Kafka robot.telemetry.v1")]
  SIM -->|"POST /api/v1/robots"| BE
  K -->|"2. consume, group telemetry-ingest"| W["Telemetry worker"]
  W -->|"3. Lua HSET + sequence guard"| R[("Redis live:v1")]
  BE -->|"4. read-only HGETALL"| R
  BE -->|Prisma SQL| PG[("PostgreSQL identity, fleet, control, mission, fleet_agent")]
  AG -->|"GET with caller token"| BE
  AG -->|"SELECT as fleet_agent_reader"| PG
  AG -.->|"read window, no group"| K
  AG -.->|"HTTPS"| BR["Amazon Bedrock, Nova Lite"]
  SIM -->|"opens the WebSocket"| CH["Command channel: missions, manual driving, emergency stop"]
  CH --- BE
  SIM --- SC["Safety controller, inside the simulator: simulated, never certified"]
  WS["Proposed: WebSocket gateway"] -.-> UI
  W -->|"insert, then commit"| MG[("MongoDB telemetry history, 30 days")]
```

## Non-negotiables shown here

- **An LLM never controls a robot.** Clear control requests are refused before any model call, and no agent tool can move a robot.
- **Kafka is never in the motion-control loop.** The command channel is a direct WebSocket (ADR-0026); Kafka would carry only audit events, which are Proposed (ADR-0008).
- **One writer per store.** Only the worker writes `live:v1:*`; the backend reads it read-only. This is the documented exception of ADR-0007.
- **Simulated safety only.** The safety controller runs inside the simulator. It is simulated and never certified functional safety.

## Status

| Element | Status |
|---|---|
| Simulator, Kafka topic, telemetry worker, Redis `live:v1` | Implemented |
| Backend auth, registry, live state; React dashboard (1 s polling, 2D/3D floor) | Implemented |
| Fleet agent (Strands, Bedrock Nova Lite, 6 read-only tools) | Implemented, and evaluated on the real stack ([README](../../apps/ai-agent/README.md#eval)). Not drawn: the incident notes in MongoDB, and the two tools that write (an approved work order, the user's display preferences) |
| Direct command channel, missions, emergency stop latch and speed limit in the simulator (ADR-0026) | Implemented |
| Manual driving from the dashboard, with a 300 ms watchdog in the simulator (ADR-0027) | Implemented |
| Control leases in PostgreSQL (ADR-0008) | Proposed. Today the backend keeps the driver in memory |
| WebSocket gateway (ADR-0010) | Proposed |
| MongoDB telemetry history (ADR-0007, Phase 2) | Implemented |

## Source of truth

- [apps/simulator/src/robofleet_simulator/kafka_sink.py](../../apps/simulator/src/robofleet_simulator/kafka_sink.py), [registration.py](../../apps/simulator/src/robofleet_simulator/registration.py), [scenarios/warehouse-1.yaml](../../apps/simulator/scenarios/warehouse-1.yaml), [command_channel.py](../../apps/simulator/src/robofleet_simulator/command_channel.py), [safety_controller.py](../../apps/simulator/src/robofleet_simulator/safety_controller.py)
- [infrastructure/compose/compose.yaml](../../infrastructure/compose/compose.yaml)
- [apps/telemetry-worker/src/robofleet_telemetry_worker/kafka_consumer.py](../../apps/telemetry-worker/src/robofleet_telemetry_worker/kafka_consumer.py), [consume_loop.py](../../apps/telemetry-worker/src/robofleet_telemetry_worker/consume_loop.py), [redis_store.py](../../apps/telemetry-worker/src/robofleet_telemetry_worker/redis_store.py), [mongo_store.py](../../apps/telemetry-worker/src/robofleet_telemetry_worker/mongo_store.py)
- [apps/backend/src/main.ts](../../apps/backend/src/main.ts), [common/auth/roles.ts](../../apps/backend/src/common/auth/roles.ts), [live-state.controller.ts](../../apps/backend/src/modules/live-state/adapters/http/live-state.controller.ts), [prisma/schema.prisma](../../apps/backend/prisma/schema.prisma)
- [apps/dashboard/vite.config.ts](../../apps/dashboard/vite.config.ts), [useLiveSnapshot.ts](../../apps/dashboard/src/fleet/useLiveSnapshot.ts), [app/views.ts](../../apps/dashboard/src/app/views.ts)
- [apps/ai-agent/README.md](../../apps/ai-agent/README.md), [safety/refuse_robot_orders.py](../../apps/ai-agent/src/robofleet_fleet_agent/safety/refuse_robot_orders.py), [agent/tools/telemetry/kafka_reader.py](../../apps/ai-agent/src/robofleet_fleet_agent/agent/tools/telemetry/kafka_reader.py), [config/settings.py](../../apps/ai-agent/src/robofleet_fleet_agent/config/settings.py), [database_setup/postgres/setup_postgres.py](../../apps/ai-agent/src/robofleet_fleet_agent/database_setup/postgres/setup_postgres.py)
- [ADR-0007](../architecture/adr/0007-data-ownership-and-stores.md), [ADR-0008](../architecture/adr/0008-control-plane-and-safety-controller.md), [ADR-0010](../architecture/adr/0010-realtime-websocket-fanout.md), [data-architecture.md](../architecture/data-architecture.md)

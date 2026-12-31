# 04. Use cases: who can do what

The dashboard has five roles. Every role gets the Overview tab (fleet KPIs, 2D/3D floor view, fleet table, alerts, robot detail), and the AI assistant chat panel sits inside that tab. Each specialist role also gets one tab of its own, which is its home tab. The admin sees every tab and is the only role that can register a robot. One thing is out of reach: asking the AI to control a robot is refused before any model call, because an LLM never controls a robot. In the Operations tab, the fleet operator and the admin send a robot to a point, follow and cancel its mission, drive it by hand, and use the simulated emergency stop.

![Use cases per role](./04-use-cases.svg)

Interactive viewer (download the HTML and open it in a browser; GitHub shows it as source): [04-use-cases.html](./04-use-cases.html)

```mermaid
flowchart TB
  OBS["OBSERVER"] --> OV["Overview tab: KPIs, 2D/3D floor, table, alerts"]
  OP["FLEET_OPERATOR"] --> OV
  ME["MAINTENANCE_ENGINEER"] --> OV
  RE["ROBOTICS_ENGINEER"] --> OV
  AD["ADMIN"] --> OV
  OV -->|"chat panel"| AI["Ask the AI assistant: 6 read-only tools"]
  AI -->|"stop robot 3?"| NO["Refused before the model: an LLM never controls a robot"]
  OP -->|home| OPS["Operations tab: large 2D map, send a robot, cancel, drive by hand, emergency stop"]
  ME -->|home| MT["Maintenance tab: health watchlist, battery, charging"]
  RE -->|home| DG["Diagnostics tab: one robot, live state + registry + raw JSON"]
  AD -->|register| RG["Registry tab: list robots, register a robot, ADMIN only"]
  AD --> OPS
```

## What the assistant can answer

The fleet agent has six read-only tools: `get_fleet_live_state`, `get_robot_live_state`, `list_registered_robots`, `get_maintenance_watchlist`, `get_maintenance_history` (fictional demo rows in its own `fleet_agent` schema) and `get_telemetry_trend` (a bounded window of the Kafka topic). Not drawn: three read-only MongoDB tools (incident notes), and two tools that write, a maintenance work order after a human approves (ADR-0020) and the user's own display preferences (ADR-0024). The API tools call the backend with the caller's own token, so the backend's RBAC applies. Today every role may read every robot.

## Status

| Use case | Status |
|---|---|
| Overview, Operations, Maintenance, Diagnostics, Registry tabs | Implemented |
| Register a robot (ADMIN, `POST /api/v1/robots`) | Implemented |
| AI assistant questions (all roles) | Implemented, and evaluated on the real stack ([fleet agent README](../../apps/ai-agent/README.md#eval)) |
| Control a robot through the AI | Refused by design (deterministic pre-check, then the model's own refusal; no tool can move a robot) |
| Send a robot to a point, cancel, emergency stop and reset (`FLEET_OPERATOR`, `ADMIN`) | Implemented (ADR-0026). Simulated safety only, never certified |
| Drive a robot by hand (`FLEET_OPERATOR`, `ADMIN`) | Implemented (ADR-0027). Simulated safety only, never certified |

## Source of truth

- [apps/dashboard/src/app/views.ts](../../apps/dashboard/src/app/views.ts)
- [apps/dashboard/src/views/OverviewView.tsx](../../apps/dashboard/src/views/OverviewView.tsx), [views/OperationsView.tsx](../../apps/dashboard/src/views/OperationsView.tsx), [views/MaintenanceView.tsx](../../apps/dashboard/src/views/MaintenanceView.tsx), [views/DiagnosticsView.tsx](../../apps/dashboard/src/views/DiagnosticsView.tsx), [views/RegistryView.tsx](../../apps/dashboard/src/views/RegistryView.tsx)
- [apps/dashboard/src/assistant/chatApi.ts](../../apps/dashboard/src/assistant/chatApi.ts), [AssistantPanel.tsx](../../apps/dashboard/src/assistant/AssistantPanel.tsx)
- [apps/backend/src/modules/fleet/adapters/http/robots.controller.ts](../../apps/backend/src/modules/fleet/adapters/http/robots.controller.ts)
- [apps/ai-agent/README.md](../../apps/ai-agent/README.md), [agent/tools/tool_list.py](../../apps/ai-agent/src/robofleet_fleet_agent/agent/tools/tool_list.py), [safety/refuse_robot_orders.py](../../apps/ai-agent/src/robofleet_fleet_agent/safety/refuse_robot_orders.py)
- [ADR-0008](../architecture/adr/0008-control-plane-and-safety-controller.md), [ADR-0027](../architecture/adr/0027-manual-driving.md), [README safety disclaimer](../../README.md)

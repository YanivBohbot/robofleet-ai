# 13. One assistant question through the cluster

The path of one chat question in the kind cluster: through the Gateway to the fleet agent pod, the token check against the backend, the Bedrock model loop with read-only tools, and the answer. It is the in-cluster view of [06-agent-request-flow](./06-agent-request-flow.md).

![Assistant request sequence in the cluster](./13-assistant-request.svg)

Interactive viewer (download the HTML and open it in a browser; GitHub shows it as source): [13-assistant-request.html](./13-assistant-request.html)

```mermaid
sequenceDiagram
  participant B as Browser
  participant G as Gateway (NGINX data plane)
  participant A as Fleet agent pod
  participant BE as Backend pod
  participant S as Stores (PostgreSQL, MongoDB, Kafka)
  participant BR as Amazon Bedrock
  B->>G: POST /assistant/v1/chat + Bearer
  G->>A: route /assistant to :8100
  A->>BE: GET /api/v1/auth/me (after token shape and rate limits)
  BE-->>A: sub + role (else 401 / 403)
  A->>BR: Converse: question + tools (no AWS keys: 503 llm_not_configured)
  BR-->>A: tool call
  A->>BE: GET /api/v1/robots (user token, backend RBAC)
  BE-->>A: robots the role may see
  A->>S: read-only: SQL reader role, MongoDB MCP, topic
  S-->>A: rows, documents, telemetry
  A->>BR: tool results
  BR-->>A: final answer
  A-->>G: 200 answer (or a proposal to approve)
  G-->>B: 200 JSON
```

Where it can stop: 401 (bad token), 403 (role refused), 413/422 (body), 429 (rate limits), 503 (`llm_not_configured`, backend down), 504 (past the 30 s deadline). A maintenance proposal is only written after a human approves it (`POST /assistant/v1/chat/approve`, see [10](./10-fleet-agent-approval-flow.svg)).

## Status

| Element | Status |
|---|---|
| Gateway route, agent pod, token check, read-only tools in the cluster | Implemented and checked (K6) |
| A real Bedrock answer from the cluster | Not verified: today the chat answers 503 `llm_not_configured` (no AWS keys loaded) |

## Source of truth

- [services/fleet-agent/src/robofleet_fleet_agent/api/pipeline/chat_pipeline.py](../../services/fleet-agent/src/robofleet_fleet_agent/api/pipeline/chat_pipeline.py), [api/app.py](../../services/fleet-agent/src/robofleet_fleet_agent/api/app.py)
- [tools/backend/backend_client.py](../../services/fleet-agent/src/robofleet_fleet_agent/tools/backend/backend_client.py), [models/bedrock.py](../../services/fleet-agent/src/robofleet_fleet_agent/models/bedrock.py)
- [infrastructure/helm/robofleet/templates/gateway/httproutes.yaml](../../infrastructure/helm/robofleet/templates/gateway/httproutes.yaml), [templates/fleet-agent/configmap.yaml](../../infrastructure/helm/robofleet/templates/fleet-agent/configmap.yaml)

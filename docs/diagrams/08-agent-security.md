# 08. Fleet agent: security layers and what each blocks

> **Status: Implemented** (step A1, `services/fleet-agent`, commit `d205db3`). Simulation-only project: these are software protections of a demo service, not certified safety functions.

The fleet agent assumes that everything around the model is untrusted: the caller, the conversation history the client sends back, and the data its tools read. It is protected by 14 layers. Each layer is a check in code, not a sentence in the prompt. The path of a question crosses layers 1 to 11. Layers 12 to 14 apply to the whole process. Even if every layer failed, no tool can move a robot, because there is no write tool.

![Fleet agent security layers](08-agent-security.svg)

Interactive version (dark/light theme, source links on every layer): [08-agent-security.html](08-agent-security.html).

## Mermaid version

```mermaid
flowchart TD
    caller["Caller: any token holder"]
    l1["1. Loopback bind - blocks remote callers"]
    l2["2. Input validation - blocks malformed input"]
    l3["3. Rate limits + token cache - blocks cost abuse and floods"]
    l4["4. Control refusal - blocks robot control before the model"]
    l5["5. Unverified history - blocks forged turns"]
    bedrock["Amazon Bedrock: Nova Lite"]
    l6["6. ToolGuard + Limits - blocks invented tools and loops"]
    l7["7. Read-only tools - blocks writes and token theft"]
    l8["8. Robot visibility check - blocks robots the caller may not see"]
    l9["9. Read-only DB role - blocks writes and other schemas"]
    l10["10. Bounded Kafka read - blocks disturbing the telemetry worker"]
    l11["11. tool_data wrapping - blocks prompt injection from data"]
    pg[("PostgreSQL schema fleet_agent")]
    backend["NestJS backend: RBAC, the only authority"]
    kafka[["Kafka robot.telemetry.v1"]]

    subgraph proc["Process-wide guards"]
        l12["12. Problem details - blocks leaking internals"]
        l13["13. JSON logs - blocks secrets in logs"]
        l14["14. Startup refusal - blocks data export to tracing vendors"]
    end

    caller -- "HTTP" --> l1
    l1 --> l2
    l2 --> l3
    l3 --> l4
    l4 -- "not control" --> l5
    l5 -- "clean history" --> bedrock
    bedrock -- "toolUse" --> l6
    l6 -- "allowed" --> l7
    l7 -- "SQL and Kafka tools" --> l8
    l8 -- "GET /robots/id with the caller token" --> backend
    l8 -- "200: read" --> l9
    l8 -- "200: read" --> l10
    l9 -- "fixed SELECT" --> pg
    l10 -- "assign, seek" --> kafka
    l11 -- "tool_data" --> bedrock
```

## What each layer does

| # | Layer | What it blocks | How (exact values from the code) |
|---|---|---|---|
| 1 | Loopback bind | Callers from the network | uvicorn binds `127.0.0.1` only (`main.py`); plain-http backend URLs are refused unless they are loopback |
| 2 | Input validation | Malformed or oversized input | Bearer token shape (b64token, 4096 chars max); body 64 KiB max; `message` 1 to 1000 chars; `history` 10 items of 4000 chars max; unknown fields refused |
| 3 | Rate limits + token cache | Cost abuse, floods of invented tokens | Per token (10/min), pre-auth shared bucket (120/min), per user from the JWT `sub` (10/min), global model budget (60/min), 4 concurrent runs. The cache holds SHA-256 hashes only, TTL 60 s (0 to 300), never past the JWT `exp` |
| 4 | Control refusal | Requests to move, stop or teleoperate a robot, or to change a mission | Deterministic FR/EN rules before any model call; a fixed refusal with `refused=true` |
| 5 | Unverified history | Forged assistant turns, fake `tool_data` tags, control requests hidden in history | `drop_control_turns` after normalizing; `<` `>` escaped; earlier assistant turns wrapped in `unverified_history` |
| 6 | ToolGuard + Limits | Invented tools, runaway loops | `BeforeToolCallEvent.cancel_tool` for any name outside the allow-list; 6 tool calls, 8 turns, 40 000 tokens, 800 output tokens per call, a deadline |
| 7 | Read-only tools (since then, two tools write: a work order after a human approves, ADR-0020; the user's own display preferences, ADR-0024; not drawn) | Any write to the backend or to the fleet; theft or misuse of the caller token | The backend client has GET calls only; the token travels in `invocation_state` and is never in the prompt, the tool schema or the messages |
| 8 | Robot visibility | Reading a robot the caller may not see through the SQL or Kafka tool | `GET /api/v1/robots/{robot_id}` with the caller token first; 403 or 404 means nothing is read |
| 9 | Read-only DB role | SQL writes, other schemas, SQL injection | Login role `fleet_agent_reader` (`USAGE` on `fleet_agent`, `SELECT` on one table), URL checked the way libpq parses it, `SELECT current_user, rolsuper` on every connection, read-only session, one fixed parameterized query, 2 s statement timeout |
| 10 | Bounded Kafka read | Disturbing the telemetry worker's consumer group | `group_id=None`, auto-commit off, at most 20 000 records or 5 s, each record validated against the event contract |
| 11 | `tool_data` wrapping | Prompt injection from robots, the backend, SQL rows or Kafka | Allow-listed fields, escaped JSON, at most 50 items or 12 000 chars, a note that the content is untrusted data |
| 12 | Problem details | Leaking internals in error responses | RFC 9457 bodies; validation errors carry the field and message, never the rejected input; unexpected errors give a generic 500 |
| 13 | JSON logs | Secrets and user content in logs | Never the token, credentials, DB URL, message, answer or tool payloads; third-party log arguments dropped; error class names only |
| 14 | Startup refusal | Sending prompts and robot data to a tracing vendor | Exit code 2 if LangSmith, OTLP or OTel exporter variables, or `LANGFUSE_BASE_URL`, are set; `OTEL_SDK_DISABLED=true` |

The diagram draws only the backend call of layer 8. The four API tools of layer 7 also call the backend directly with the caller's token (`tools/backend/`), and the backend's RBAC applies to each call.

## Residual risks (accepted in ADR-0017)

1. `fleet_agent_reader` keeps PUBLIC's default `CONNECT` and `TEMPORARY` on the shared dev database; a production database would revoke them.
2. A token revoked within the cache TTL can still reach the model for up to TTL seconds if the run calls no backend tool.
3. The token cache delays a pre-auth lockout, but does not prevent it. A local process flooding invented tokens can still cause 429s, mitigated by the loopback-only bind.
4. A user demoted within the TTL keeps reaching the model for up to TTL seconds. Every tool call still gets the backend's 403, so no data leaks.
5. The cache's discard markers are bounded (4,096). An extreme burst of discards during one token check could forget the oldest one.
6. A control request split between roles ("Shall I stop robot 3?" / "yes"), or across user turns, is not caught by the history guardrail. It is left to the prompt and to the read-only tools.

## Source of truth

Verified at commit `d205db3631f0cad18d2d68fd0aca14bd6e8eec70` (file paths updated after the `api/` reorganization into `pipeline/`, `security/` and `contract/`, 2026-12-16):

- [`main.py`](../../services/fleet-agent/src/robofleet_fleet_agent/main.py), [`config/settings.py`](../../services/fleet-agent/src/robofleet_fleet_agent/config/settings.py), [`config/connection_urls.py`](../../services/fleet-agent/src/robofleet_fleet_agent/config/connection_urls.py), [`config/tracing_guard.py`](../../services/fleet-agent/src/robofleet_fleet_agent/config/tracing_guard.py), [`config/json_logs.py`](../../services/fleet-agent/src/robofleet_fleet_agent/config/json_logs.py)
- [`api/security/bearer_token.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/security/bearer_token.py), [`api/contract/schemas.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/contract/schemas.py), [`api/pipeline/chat_pipeline.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/pipeline/chat_pipeline.py), [`api/security/rate_limits.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/security/rate_limits.py), [`api/security/token_cache.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/security/token_cache.py), [`api/contract/problems.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/contract/problems.py), [`api/app.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/app.py)
- [`guardrails/refusal.py`](../../services/fleet-agent/src/robofleet_fleet_agent/guardrails/refusal.py), [`context/conversation.py`](../../services/fleet-agent/src/robofleet_fleet_agent/context/conversation.py), [`context/request_context.py`](../../services/fleet-agent/src/robofleet_fleet_agent/context/request_context.py), [`context/tool_data.py`](../../services/fleet-agent/src/robofleet_fleet_agent/context/tool_data.py)
- [`hooks/tool_guard.py`](../../services/fleet-agent/src/robofleet_fleet_agent/hooks/tool_guard.py), [`hooks/audit_log.py`](../../services/fleet-agent/src/robofleet_fleet_agent/hooks/audit_log.py), [`resilience/limits.py`](../../services/fleet-agent/src/robofleet_fleet_agent/resilience/limits.py)
- [`tools/registry.py`](../../services/fleet-agent/src/robofleet_fleet_agent/tools/registry.py), [`tools/backend/backend_client.py`](../../services/fleet-agent/src/robofleet_fleet_agent/tools/backend/backend_client.py), [`tools/backend/robot_access.py`](../../services/fleet-agent/src/robofleet_fleet_agent/tools/backend/robot_access.py), [`tools/backend/records.py`](../../services/fleet-agent/src/robofleet_fleet_agent/tools/backend/records.py)
- [`tools/sql/maintenance_store.py`](../../services/fleet-agent/src/robofleet_fleet_agent/tools/sql/maintenance_store.py), [`tools/sql/maintenance_history.py`](../../services/fleet-agent/src/robofleet_fleet_agent/tools/sql/maintenance_history.py), [`postgres_setup/reader_role.py`](../../services/fleet-agent/src/robofleet_fleet_agent/postgres_setup/reader_role.py)
- [`tools/kafka/kafka_reader.py`](../../services/fleet-agent/src/robofleet_fleet_agent/tools/kafka/kafka_reader.py), [`tools/kafka/telemetry_trends.py`](../../services/fleet-agent/src/robofleet_fleet_agent/tools/kafka/telemetry_trends.py)
- [`prompts/fleet_assistant.md`](../../services/fleet-agent/src/robofleet_fleet_agent/prompts/fleet_assistant.md)
- [`services/fleet-agent/ARCHITECTURE.md`](../../services/fleet-agent/ARCHITECTURE.md) (section 3, security properties), [ADR-0017](../architecture/adr/0017-strands-agents-on-bedrock.md) (Risks)

## Status notes

- **Implemented:** all 14 layers (step A1, 2026-12-13, revised after the security review of 2026-12-13). The README lists the live smoke test against the real stack and the eval as not yet run, so no eval score is claimed here.
- **Proposed, not built:** step A2 (MCP tools, persistent memory), step B (a maintenance copilot whose proposals need explicit human approval and go through the backend's normal authorization and validation), and deployment to Amazon Bedrock AgentCore. Each will need its own review of these layers.

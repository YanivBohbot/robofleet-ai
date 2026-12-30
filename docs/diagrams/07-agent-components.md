# 07. Fleet agent: how it is built, folder by folder

> **Status: Implemented** (step A1, `services/fleet-agent`, built on `strands-agents` 1.69.0, commit `d205db3`; now on 1.70.0, PR #66). The items in the "Proposed" section below are not built.
>
> **Changed on 2026-12-30:** the token cache was removed ([ADR-0017](../architecture/adr/0017-strands-agents-on-bedrock.md)). The text and the Mermaid version are up to date; the picture and the interactive version still show it.

The fleet agent is one Python service with one folder per concern. `api/` owns the HTTP contract and the order of the checks. `safety/` refuses control requests without the model. `agent/` assembles a new Strands `Agent` for each request from the parts in the shaded box: the system prompt, the Bedrock model, the hooks, the conversation and request context, and the limits and retries. The six tools are all read-only. (Since then, two tools that write were added, not drawn here: `propose_maintenance`, after a human approves, ADR-0020, and `set_user_preference`, the user's own display, ADR-0024.) They live in three folders, one per kind of data source: the backend REST API, the agent's own PostgreSQL schema, and the telemetry Kafka topic.

![Fleet agent components](07-agent-components.svg)

Interactive version (dark/light theme, source links on every box): [07-agent-components.html](07-agent-components.html).

## Mermaid version

```mermaid
flowchart TD
    dash["Dashboard chat: chatApi.ts, caller token"]
    evals["evals/: 13 cases, deterministic graders"]
    main["main.py: tracing refusal, uvicorn 127.0.0.1"]
    config["config/: FLEET_AGENT_* settings, JSON logs"]
    api["api/: FastAPI app, pipeline/ step order, security/ access and limits, contract/"]
    guard["safety/: control pre-check, fixed answers"]

    subgraph agentbox["Strands Agent assembled per request - agent/run_agent.py"]
        agents["agent/: Agent.invoke_async, structured_output_model=FleetAnswer"]
        prompts["agent/instructions.md: system_prompt"]
        models["agent/model.py: BedrockModel, model="]
        hooks["safety/tool_guard.py, monitoring/tool_calls.py: ToolGuard, AuditLog, hooks="]
        context["tools/fleet_request.py, tools/tool_data.py, memory/: invocation_state, tool_data, ContextManager"]
        resil["agent/limits.py, agent/model.py: Limits, Deadline, ModelRetryStrategy"]
    end

    bedrock["Amazon Bedrock: Nova Lite or Nova Micro"]
    registry["tools/registry.py: allow-list of 6 read-only tools"]
    tapi["tools/backend/: 4 GET tools, robot_access check"]
    tsql["tools/maintenance/: maintenance history, one fixed query"]
    tstream["tools/telemetry/: telemetry trend over 1-15 min"]
    backend["NestJS backend: public REST API, RBAC"]
    pg[("PostgreSQL schema fleet_agent")]
    kafka[["Kafka robot.telemetry.v1"]]
    db["database_setup/postgres/: robofleet-fleet-agent-db CLI"]

    dash -- "POST /assistant/v1/chat" --> api
    evals -- "same HTTP contract" --> api
    main -- "create_app" --> api
    main -- "settings" --> config
    api -- "pre-check" --> guard
    api -- "run_fleet_agent" --> agents
    models -- "Converse stream" --> bedrock
    agents -- "tools=" --> registry
    registry --> tsql
    registry --> tapi
    registry --> tstream
    tsql -- "robot_access" --> tapi
    tstream -- "robot_access" --> tapi
    tapi -- "GET, caller token" --> backend
    tsql -- "SELECT as fleet_agent_reader" --> pg
    tstream -- "read, no group, no commit" --> kafka
    db -- "migrate, seed, reader role" --> pg
```

## Folder by folder

| Folder | Role | Strands concept used | Main files |
|---|---|---|---|
| `main.py` | Entry point: JSON logs, refuse to start if a tracing export variable is set, uvicorn on 127.0.0.1 | Telemetry: the spans go nowhere, `OTEL_SDK_DISABLED=true` | `main.py` |
| `config/` | `FLEET_AGENT_*` settings (pydantic-settings), the setup commands' settings, URL checks, the tracing refusal, JSON log format | none | `settings.py`, `setup_settings.py`, `connection_urls.py`, `store_roles.py`, `tracing_guard.py`, `json_logs.py` |
| `api/` | FastAPI routes, the order of the checks, auth shape, rate limits, problem details | Strands exceptions mapped to HTTP | `app.py`, `routes/question.py`, `security/access_check.py`, `security/rate_limits.py` |
| `safety/` | Deterministic FR/EN refusal of control requests, fixed answers | none (runs before the model) | `refusal.py`, `fixed_answers.py`, `preference_request.py` |
| `agent/` | Builds and runs one `Agent` per request, reads the structured answer | `Agent`, `invoke_async`, `structured_output_model`, `callback_handler=None` | `build_agent.py`, `run_agent.py`, `answer.py` |
| `agent/` (the instructions) | System prompt as a Markdown file, header comment stripped | `system_prompt` | `instructions.md`, `instructions.py` |
| `agent/` (the model) | The shared Bedrock model (Nova Lite, temperature 0.1, 800 output tokens) | `BedrockModel` | `model.py` |
| `safety/`, `monitoring/` (the hooks) | Allow-list and tool budget before each tool call; one audit line after it; one log line per model call (since 2026-12-25, not drawn above) | `HookProvider`, `BeforeToolCallEvent.cancel_tool`, `AfterToolCallEvent`, `BeforeModelCallEvent`, `AfterModelCallEvent` | `safety/tool_guard.py`, `monitoring/tool_calls.py`, `monitoring/model_calls.py` |
| `tools/failed_calls.py` (middleware, since 2026-12-25, not drawn above) | Wraps each call of our own tools: maps backend errors, retries a transient failure once inside one pair of hooks | `Agent.add_middleware`, `ExecuteToolStage` | `failed_calls.py` |
| `tools/`, `memory/`, `agent/` (what travels with a question) | Caller token and data sources per request; how much of the conversation is sent; untrusted-data wrapping; the agent state and the hints added to a new question (since 2026-12-25, not drawn above) | `invocation_state` / `ToolContext`, `ContextManager` (since 2026-12-25; the exported SVG and HTML still show the old `conversation_manager=`), `agent.state`, `ContextInjector` | `tools/fleet_request.py`, `tools/tool_data.py`, `memory/conversation_memory.py`, `memory/agent_state.py`, `agent/turn_context.py`, `agent/display_preferences.py` |
| `agent/` (the limits) | Turns, tokens and structured-output attempts; deadline; Bedrock retries | `Limits`, `cancel_signal`, `ModelRetryStrategy` | `limits.py`, `model.py` |
| `tools/backend/` | 4 tools over the backend's GET endpoints with the caller's token; the robot access check | `@tool(context=True)` | `fleet_live.py`, `robot_registry.py`, `fleet_health.py`, `backend_client.py`, `robot_access.py` |
| `tools/maintenance/` | Maintenance history from the agent's own table (fictional demo rows) | `@tool(context=True)` | `maintenance_history.py`, `maintenance_store.py` |
| `tools/telemetry/` | Battery and temperature trend from `robot.telemetry.v1` | `@tool(context=True)` | `telemetry_trends.py`, `kafka_reader.py`, `trend_math.py` |
| `database_setup/postgres/` | `robofleet-fleet-agent-db`: migration, seed and the read-only role. The only writer of the `fleet_agent` schema | none | `apply.py`, `reader_role.py`, `migrations/`, `seed/` |
| `evals/` | Calls the running agent over HTTP like the dashboard and grades the answers without an LLM judge | none | `runner.py`, `graders.py`, `evals/fleet_eval.jsonl` |

Each Strands API in this table was checked in the installed package `strands-agents` 1.69.0: `strands/agent/agent.py` (`Agent`, `invoke_async(invocation_state, limits, cancel_signal)`, `structured_output_model`), `strands/hooks/events.py` (`BeforeToolCallEvent.cancel_tool`, `AfterToolCallEvent`), `strands/types/agent.py` (`Limits`), `strands/event_loop/_retry.py` (`ModelRetryStrategy`), and `strands/types/tools.py` (`invocation_state`). Checked in 1.70.0: `ContextManager` and `Offload` (`strands/context_manager/`), the middleware row (`strands/middleware/stages.py`), the model-call events (`strands/hooks/events.py`), `agent.state` (`strands/types/json_dict.py`) and `ContextInjector` (`strands/vended_plugins/context_injector/plugin.py`).

## Source of truth

Verified at commit `d205db3631f0cad18d2d68fd0aca14bd6e8eec70` (file paths updated after the `api/` reorganizations of 2026-12-16 and 2026-12-30):

- [`main.py`](../../services/fleet-agent/src/robofleet_fleet_agent/main.py), [`config/settings.py`](../../services/fleet-agent/src/robofleet_fleet_agent/config/settings.py), [`config/connection_urls.py`](../../services/fleet-agent/src/robofleet_fleet_agent/config/connection_urls.py), [`config/json_logs.py`](../../services/fleet-agent/src/robofleet_fleet_agent/config/json_logs.py)
- [`api/app.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/app.py), [`api/routes/question.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/routes/question.py), [`api/contract/schemas.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/contract/schemas.py)
- [`safety/refusal.py`](../../services/fleet-agent/src/robofleet_fleet_agent/safety/refusal.py), [`safety/fixed_answers.py`](../../services/fleet-agent/src/robofleet_fleet_agent/safety/fixed_answers.py)
- [`agent/run_agent.py`](../../services/fleet-agent/src/robofleet_fleet_agent/agent/run_agent.py), [`agent/answer.py`](../../services/fleet-agent/src/robofleet_fleet_agent/agent/answer.py)
- [`agent/instructions.md`](../../services/fleet-agent/src/robofleet_fleet_agent/agent/instructions.md), [`agent/instructions.py`](../../services/fleet-agent/src/robofleet_fleet_agent/agent/instructions.py), [`agent/model.py`](../../services/fleet-agent/src/robofleet_fleet_agent/agent/model.py)
- [`safety/tool_guard.py`](../../services/fleet-agent/src/robofleet_fleet_agent/safety/tool_guard.py), [`monitoring/tool_calls.py`](../../services/fleet-agent/src/robofleet_fleet_agent/monitoring/tool_calls.py)
- [`tools/fleet_request.py`](../../services/fleet-agent/src/robofleet_fleet_agent/tools/fleet_request.py), [`memory/conversation_memory.py`](../../services/fleet-agent/src/robofleet_fleet_agent/memory/conversation_memory.py), [`tools/tool_data.py`](../../services/fleet-agent/src/robofleet_fleet_agent/tools/tool_data.py)
- [`agent/limits.py`](../../services/fleet-agent/src/robofleet_fleet_agent/agent/limits.py), [`agent/model.py`](../../services/fleet-agent/src/robofleet_fleet_agent/agent/model.py)
- [`tools/registry.py`](../../services/fleet-agent/src/robofleet_fleet_agent/tools/registry.py), [`tools/backend/`](../../services/fleet-agent/src/robofleet_fleet_agent/tools/backend/), [`tools/maintenance/`](../../services/fleet-agent/src/robofleet_fleet_agent/tools/maintenance/), [`tools/telemetry/`](../../services/fleet-agent/src/robofleet_fleet_agent/tools/telemetry/)
- [`database_setup/postgres/apply.py`](../../services/fleet-agent/src/robofleet_fleet_agent/database_setup/postgres/apply.py), [`database_setup/postgres/reader_role.py`](../../services/fleet-agent/src/robofleet_fleet_agent/database_setup/postgres/reader_role.py), [`database_setup/postgres/migrations/0001_maintenance_event.sql`](../../services/fleet-agent/src/robofleet_fleet_agent/database_setup/postgres/migrations/0001_maintenance_event.sql)
- [`evals/runner.py`](../../services/fleet-agent/src/robofleet_fleet_agent/evals/runner.py), [`evals/graders.py`](../../services/fleet-agent/src/robofleet_fleet_agent/evals/graders.py), [`evals/fleet_eval.jsonl`](../../services/fleet-agent/evals/fleet_eval.jsonl)
- [`apps/frontend/src/assistant/chatApi.ts`](../../apps/frontend/src/assistant/chatApi.ts)
- [`services/fleet-agent/README.md`](../../services/fleet-agent/README.md), [`services/fleet-agent/ARCHITECTURE.md`](../../services/fleet-agent/ARCHITECTURE.md), [ADR-0017](../architecture/adr/0017-strands-agents-on-bedrock.md)

## Status notes

- **Implemented:** every box and arrow above (step A1, 2026-12-13).
- **Not used on purpose in A1** (ADR-0017, ARCHITECTURE.md): `strands-agents-tools` (archived; it ships write-capable tools), MCP clients, session managers, multi-agent patterns (Graph, Swarm) and Bedrock Guardrails.
- **Proposed, not built** (none of these folders exists yet):
  - step A2: MCP tools (`tools/incident_notes/`) and persistent memory (`memory/`);
  - step B: a maintenance copilot that proposes actions, with explicit human approval; an LLM never controls a robot;
  - deployment to Amazon Bedrock AgentCore, which ADR-0017 lists as "possible later (Phase 8)".

# 07. Fleet agent: how it is built, folder by folder

> **Status: Implemented** (`apps/ai-agent`, checked at commit `0dcee38`; `strands-agents` 1.70.0). The same folders explained on one page: [ARCHITECTURE.md](../../apps/ai-agent/ARCHITECTURE.md).

The fleet agent is one Python service with one folder per concern. `api/` owns the HTTP contract and the order of the checks. `safety/` refuses control requests without the model. `agent/` (the shaded box) builds a new Strands `Agent` for each question and runs it: the instructions, the Bedrock model, the limits, the form of the answer. It adds the user's conversation from `memory/`, the hooks of `safety/` and `monitoring/`, and the tools. The tools live in five folders of `tools/`, one per subject. They only read, except two: `propose_maintenance`, which writes a work order after a human approves (ADR-0020), and `set_user_preference`, the user's own display (ADR-0024).

![Fleet agent components](07-agent-components.svg)

Interactive version (dark/light theme, source links on every box): [07-agent-components.html](07-agent-components.html).

## Mermaid version

```mermaid
flowchart TD
    dash["Dashboard chat: chatApi.ts, caller token"]
    evals["evals/: 36 questions, graded by code"]
    main["main.py: starts the service on 127.0.0.1"]
    config["config/: settings, URL checks, JSON logs"]
    api["api/: receives the question and answers - routes/, security/, contract/"]
    safety["safety/: refuses robot orders, and the ToolGuard hook"]

    subgraph agentbox["agent/ - the Strands Agent of one question"]
        run["run_agent.py: asks, or resumes a decision, agent.stream_async"]
        build["build_agent.py: one new Agent per question"]
        limits["limits.py: turns, tokens, deadline, limits="]
        model["bedrock_model.py: BedrockModel and retries, model="]
        instructions["instructions.md: what the model is told, system_prompt="]
        answer["agent_answer.py: FleetAnswer, structured_output_model="]
    end

    bedrock["Amazon Bedrock: Nova Lite or Nova Micro"]
    memory["memory/: one conversation per user, session_manager="]
    monitoring["monitoring/: request, tool and model logs, hooks="]
    toollist["tools/tool_list.py: the only tools it may call, tools="]
    tnotes["tools/incident_notes/: notes and shift reports, read-only MCP server"]
    tmaint["tools/maintenance/: history, propose a work order that a human approves"]
    tbackend["tools/backend/: robots now, registry, watchlist"]
    ttel["tools/telemetry/: trend over the last 1-15 min"]
    tprefs["tools/preferences/: how answers are displayed, kept in agent.state"]
    mongo[("MongoDB fleet_agent: incident notes")]
    pg[("PostgreSQL fleet_agent: maintenance, work orders")]
    backend["NestJS backend: public REST API, RBAC"]
    kafka[["Kafka robot.telemetry.v1"]]
    dbsetup["database_setup/: two setup commands, run before the service"]

    dash -- "question" --> api
    evals -- "same HTTP contract" --> api
    main -- "create_app" --> api
    main -- "settings" --> config
    api -- "check" --> safety
    api -- "run_fleet_agent" --> run
    run -- "builds" --> build
    model -- "HTTPS" --> bedrock
    build --> memory
    build --> toollist
    build --> monitoring
    toollist --> tnotes
    toollist --> tmaint
    toollist --> tbackend
    toollist --> ttel
    toollist --> tprefs
    tmaint -- "robot_access" --> tbackend
    ttel -- "robot_access" --> tbackend
    tnotes -- "read" --> mongo
    tmaint -- "SELECT, INSERT after approval" --> pg
    tbackend -- "GET, caller token" --> backend
    ttel -- "read, no group, no commit" --> kafka
    dbsetup -- "writes" --> mongo
    dbsetup -- "writes" --> pg
```

## Folder by folder

| Folder | Role | Strands concept used | Main files |
|---|---|---|---|
| `main.py` | Entry point: JSON logs, refuse to start if a tracing export variable is set, uvicorn on 127.0.0.1 | Telemetry: the spans go nowhere, `OTEL_SDK_DISABLED=true` | `main.py` |
| `config/` | `FLEET_AGENT_*` settings (pydantic-settings), the setup commands' settings, URL checks, the tracing refusal, JSON log format | none | `settings.py`, `setup_settings.py`, `connection_urls.py`, `store_roles.py`, `tracing_guard.py`, `json_logs.py` |
| `api/` | FastAPI routes, the order of the checks, auth shape, rate limits, problem details | Strands exceptions mapped to HTTP | `app.py`, `routes/ask_question.py`, `security/access_check.py`, `security/rate_limits.py` |
| `safety/` | Deterministic FR/EN refusal of control requests, fixed answers | none (runs before the model) | `refuse_robot_orders.py`, `fixed_answers.py`, `preference_request.py` |
| `agent/` | Builds and runs one `Agent` per request, reads the structured answer | `Agent`, `stream_async`, `structured_output_model`, `callback_handler=None` | `build_agent.py`, `run_agent.py`, `agent_answer.py` |
| `agent/` (the instructions) | System prompt as a Markdown file, header comment stripped | `system_prompt` | `instructions.md`, `load_instructions.py` |
| `agent/` (the model) | The shared Bedrock model (Nova Lite, temperature 0.1, 800 output tokens) | `BedrockModel` | `bedrock_model.py` |
| `safety/`, `monitoring/` (the hooks) | Allow-list and tool budget before each tool call; one audit line after it; one log line per model call | `HookProvider`, `BeforeToolCallEvent.cancel_tool`, `AfterToolCallEvent`, `BeforeModelCallEvent`, `AfterModelCallEvent` | `safety/tool_guard.py`, `monitoring/tool_calls.py`, `monitoring/model_calls.py` |
| `tools/failed_tool_calls.py` (middleware, not drawn above) | Wraps each call of our own tools: maps backend errors, retries a transient failure once inside one pair of hooks | `Agent.add_middleware`, `ExecuteToolStage` | `failed_tool_calls.py` |
| `tools/`, `memory/`, `agent/` (what travels with a question) | Caller token and data sources per request; how much of the conversation is sent; untrusted-data wrapping; the agent state and the hints added to a new question | `invocation_state` / `ToolContext`, `ContextManager`, `agent.state`, `ContextInjector` | `tools/fleet_request.py`, `tools/mark_as_data.py`, `memory/conversation_memory.py`, `memory/agent_state.py`, `agent/question_context.py`, `agent/display_preferences.py` |
| `agent/` (the limits) | Turns, tokens and structured-output attempts; deadline; Bedrock retries | `Limits`, `cancel_signal`, `ModelRetryStrategy` | `limits.py`, `bedrock_model.py` |
| `tools/backend/` | 4 tools over the backend's GET endpoints with the caller's token; the robot access check | `@tool(context=True)` | `live_state_tools.py`, `robot_registry.py`, `maintenance_watchlist.py`, `backend_client.py`, `robot_access.py` |
| `tools/maintenance/` | Maintenance history from the agent's own table (fictional demo rows); the proposal of a work order, written after a human approves | `@tool(context=True)`, `tool_context.interrupt` | `maintenance_history.py`, `maintenance_store.py`, `propose_maintenance.py`, `work_order_store.py` |
| `tools/telemetry/` | Battery and temperature trend from `robot.telemetry.v1` | `@tool(context=True)` | `telemetry_trends.py`, `kafka_reader.py`, `trend_math.py` |
| `tools/incident_notes/` | Incident notes and shift reports, through the read-only MongoDB MCP server | `MCPClient` | `mongodb_tools.py`, `mcp_server.py`, `mcp_result_wrapper.py`, `mcp_restart.py` |
| `tools/preferences/` | How this user wants the answers displayed | `@tool(context=True)`, `agent.state` | `user_preference.py` |
| `database_setup/postgres/` | `robofleet-fleet-agent-db`: tables, fictional rows, and the two roles the agent logs in as | none | `setup_postgres.py`, `reader_role.py`, `writer_role.py`, `migrations/`, `seed/` |
| `database_setup/mongodb/` | `robofleet-fleet-agent-mongo-db`: the incident notes and their read-only user | none | `setup_mongodb.py`, `collections.py`, `demo_documents.py` |
| `evals/` | Calls the running agent over HTTP like the dashboard and grades the answers without an LLM judge | none | `run_evaluation.py`, `graders.py`, `evals/fleet_eval.jsonl` |

Each Strands API in this table was checked in the installed package `strands-agents` 1.70.0: `strands/agent/agent.py` (`Agent`, `stream_async(invocation_state, limits, cancel_signal)`, `structured_output_model`), `strands/hooks/events.py` (`BeforeToolCallEvent.cancel_tool`, `AfterToolCallEvent`), `strands/types/agent.py` (`Limits`), `strands/retry/model_retry_strategy.py` (`ModelRetryStrategy`), and `strands/types/tools.py` (`invocation_state`), `ContextManager` and `Offload` (`strands/context_manager/`), the middleware row (`strands/middleware/stages.py`), the model-call events (`strands/hooks/events.py`), `agent.state` (`strands/types/json_dict.py`) and `ContextInjector` (`strands/vended_plugins/context_injector/plugin.py`).

## Source of truth

Verified at commit `0dcee384f0a73de7dc023e62045f121b1f911b17`:

- [`main.py`](../../apps/ai-agent/src/robofleet_fleet_agent/main.py), [`config/settings.py`](../../apps/ai-agent/src/robofleet_fleet_agent/config/settings.py), [`config/connection_urls.py`](../../apps/ai-agent/src/robofleet_fleet_agent/config/connection_urls.py), [`config/json_logs.py`](../../apps/ai-agent/src/robofleet_fleet_agent/config/json_logs.py)
- [`api/app.py`](../../apps/ai-agent/src/robofleet_fleet_agent/api/app.py), [`api/routes/ask_question.py`](../../apps/ai-agent/src/robofleet_fleet_agent/api/routes/ask_question.py), [`api/contract/chat_schemas.py`](../../apps/ai-agent/src/robofleet_fleet_agent/api/contract/chat_schemas.py)
- [`safety/refuse_robot_orders.py`](../../apps/ai-agent/src/robofleet_fleet_agent/safety/refuse_robot_orders.py), [`safety/fixed_answers.py`](../../apps/ai-agent/src/robofleet_fleet_agent/safety/fixed_answers.py)
- [`agent/run_agent.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/run_agent.py), [`agent/agent_answer.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/agent_answer.py)
- [`agent/instructions.md`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/instructions.md), [`agent/load_instructions.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/load_instructions.py), [`agent/bedrock_model.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/bedrock_model.py)
- [`safety/tool_guard.py`](../../apps/ai-agent/src/robofleet_fleet_agent/safety/tool_guard.py), [`monitoring/tool_calls.py`](../../apps/ai-agent/src/robofleet_fleet_agent/monitoring/tool_calls.py)
- [`tools/fleet_request.py`](../../apps/ai-agent/src/robofleet_fleet_agent/tools/fleet_request.py), [`memory/conversation_memory.py`](../../apps/ai-agent/src/robofleet_fleet_agent/memory/conversation_memory.py), [`tools/mark_as_data.py`](../../apps/ai-agent/src/robofleet_fleet_agent/tools/mark_as_data.py)
- [`agent/limits.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/limits.py), [`agent/bedrock_model.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/bedrock_model.py)
- [`tools/tool_list.py`](../../apps/ai-agent/src/robofleet_fleet_agent/tools/tool_list.py), [`tools/backend/`](../../apps/ai-agent/src/robofleet_fleet_agent/tools/backend/), [`tools/maintenance/`](../../apps/ai-agent/src/robofleet_fleet_agent/tools/maintenance/), [`tools/telemetry/`](../../apps/ai-agent/src/robofleet_fleet_agent/tools/telemetry/), [`tools/incident_notes/`](../../apps/ai-agent/src/robofleet_fleet_agent/tools/incident_notes/), [`tools/preferences/`](../../apps/ai-agent/src/robofleet_fleet_agent/tools/preferences/)
- [`database_setup/postgres/setup_postgres.py`](../../apps/ai-agent/src/robofleet_fleet_agent/database_setup/postgres/setup_postgres.py), [`database_setup/postgres/reader_role.py`](../../apps/ai-agent/src/robofleet_fleet_agent/database_setup/postgres/reader_role.py), [`database_setup/postgres/migrations/0001_maintenance_event.sql`](../../apps/ai-agent/src/robofleet_fleet_agent/database_setup/postgres/migrations/0001_maintenance_event.sql)
- [`evals/run_evaluation.py`](../../apps/ai-agent/src/robofleet_fleet_agent/evals/run_evaluation.py), [`evals/graders.py`](../../apps/ai-agent/src/robofleet_fleet_agent/evals/graders.py), [`evals/fleet_eval.jsonl`](../../apps/ai-agent/evals/fleet_eval.jsonl)
- [`apps/dashboard/src/assistant/chatApi.ts`](../../apps/dashboard/src/assistant/chatApi.ts)
- [`apps/ai-agent/README.md`](../../apps/ai-agent/README.md), [`apps/ai-agent/ARCHITECTURE.md`](../../apps/ai-agent/ARCHITECTURE.md), [ADR-0017](../architecture/adr/0017-strands-agents-on-bedrock.md)

## Status notes

- **Implemented:** every box and arrow above.
- **Implemented, not drawn:** the live progress route (`api/routes/ask_question_live.py`), the middleware.
- **Not used, on purpose:** see [strands-concepts.md](../../apps/ai-agent/docs/strands-concepts.md#not-used-on-purpose).
- **Proposed:** deployment to Amazon Bedrock AgentCore, which ADR-0017 lists as "possible later (Phase 8)".

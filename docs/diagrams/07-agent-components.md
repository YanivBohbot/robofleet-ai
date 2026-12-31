# 07. Fleet agent: how it is built, folder by folder

> **Status: Implemented** (`apps/ai-agent`, checked at commit `0dcee38`; `strands-agents` 1.70.0). The same folders explained on one page: [ARCHITECTURE.md](../../apps/ai-agent/ARCHITECTURE.md).

The fleet agent is one Python service. `api/` owns the HTTP contract and the order of the checks. `safety/` refuses control requests without the model. Everything agentic is in `agent/` (the shaded box), with one folder per Strands building block: each argument of `Agent(...)` in `build_agent.py` has its folder. A file is filed by what it is in Strands, not by what it touches: `display_preferences.py` reads the state, but it is a middleware. The tools live in five folders of `agent/tools/`, one per subject. They only read, except two: `propose_maintenance`, which writes a work order after a human approves (ADR-0020), and `set_user_preference`, the user's own display (ADR-0024).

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
    safety["safety/: refuses robot orders, fixed answers"]

    subgraph agentbox["agent/ - one folder per Strands building block"]
        run["run_agent.py: answers one question, within limits.py"]
        approval["approval/: a waiting proposal, and the run that continues with the decision"]
        build["build_agent.py: one new Agent per question"]
        models["models/: Amazon Nova, model="]
        retries["retries/: when to call the model again, retry_strategy="]
        prompts["prompts/: what the model is told, system_prompt="]
        answer["structured_output/: the form of the answer, structured_output_model="]
        context["context/: recent messages and a reminder, context_manager= and plugins="]
        memory["memory/: one conversation per user, session_manager="]
        hooks["hooks/: tool guard, logs, hooks="]
        middleware["middleware/: failed calls, preferences, add_middleware()"]
        toollist["tools/tool_list.py: the only tools it may call, tools="]
        tnotes["tools/incident_notes/: notes and shift reports, read-only MCP server"]
        tmaint["tools/maintenance/: history, propose a work order that a human approves"]
        tbackend["tools/backend/: robots now, registry, watchlist"]
        ttel["tools/telemetry/: trend over the last 1-15 min"]
        tprefs["tools/preferences/: how answers are displayed"]
        state["state/: a few facts per user, agent.state"]
    end

    bedrock["Amazon Bedrock: Nova Lite or Nova Micro"]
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
    api -- "question" --> run
    api -- "decision" --> approval
    approval --> run
    run -- "builds" --> build
    build --> models
    build --> retries
    build --> prompts
    build --> answer
    build --> context
    build --> memory
    build --> hooks
    build --> middleware
    build --> toollist
    models -- "HTTPS" --> bedrock
    toollist --> tnotes
    toollist --> tmaint
    toollist --> tbackend
    toollist --> ttel
    toollist --> tprefs
    tbackend & ttel & tmaint & tprefs -- "writes" --> state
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
| `agent/` | Builds and runs one `Agent` per question; turns, tokens and deadline; the caller's token, which the model never sees | `Agent`, `stream_async`, `callback_handler=None`, `Limits`, `cancel_signal`, `invocation_state` | `build_agent.py`, `run_agent.py`, `limits.py`, `fleet_request.py` |
| `agent/prompts/` | The system prompt as a Markdown file (header comment stripped), and the notes of the optional tools | `system_prompt` | `instructions.md`, `load_instructions.py`, `tool_notes.py` |
| `agent/models/` | The shared Bedrock model (Nova Lite, temperature 0.1, 800 output tokens) and its timeouts | `BedrockModel` | `bedrock_model.py` |
| `agent/retries/` | One more try when a model call fails | `ModelRetryStrategy` | `model_retries.py` |
| `agent/structured_output/` | The form the model fills in, and what the API gets from it | `structured_output_model` | `fleet_answer.py`, `agent_answer.py` |
| `agent/state/` | A few facts and settings about one user; the tools write them | `agent.state` | `fleet_state.py`, `update_state.py` |
| `agent/context/` | How much of the conversation is sent; the reminder and the hints added to a new question | `ContextManager`, `ContextInjector` | `recent_messages.py`, `question_context.py` |
| `agent/memory/` | Saves each user's conversation and state in a local file; one run at a time per user | `SnapshotSessionManager` | `conversation_memory.py` |
| `agent/hooks/` | Allow-list and tool budget before each tool call; one log line per tool call and per model call; MCP results marked as data | `HookProvider`, `BeforeToolCallEvent.cancel_tool`, `AfterToolCallEvent`, `BeforeModelCallEvent`, `AfterModelCallEvent` | `tool_guard.py`, `tool_call_log.py`, `model_call_log.py`, `mcp_result_wrapper.py` |
| `agent/middleware/` | Maps the backend's errors and tries a dropped call again; restarts a dead MCP server; adds the user's preferences to the prompt | `Agent.add_middleware`, `ExecuteToolStage`, `InvokeModelStage` | `failed_tool_calls.py`, `mcp_restart.py`, `display_preferences.py` |
| `agent/approval/` | Is a proposal waiting? Continues the run with the human's decision | interrupts, `take_snapshot` | `pending_proposals.py`, `resume_agent.py` |
| `agent/tools/` | The list of the tools; the data sources they use; every result marked as untrusted data | `ToolContext` | `tool_list.py`, `data_sources.py`, `mark_as_data.py` |
| `agent/tools/backend/` | 4 tools over the backend's GET endpoints with the caller's token; the robot access check | `@tool(context=True)` | `live_state_tools.py`, `robot_registry.py`, `maintenance_watchlist.py`, `backend_client.py`, `robot_access.py` |
| `agent/tools/maintenance/` | Maintenance history from the agent's own table (fictional demo rows); the proposal of a work order, written after a human approves | `@tool(context=True)`, `tool_context.interrupt` | `maintenance_history.py`, `maintenance_store.py`, `propose_maintenance.py`, `work_order_store.py` |
| `agent/tools/telemetry/` | Battery and temperature trend from `robot.telemetry.v1` | `@tool(context=True)` | `telemetry_trends.py`, `kafka_reader.py`, `trend_math.py` |
| `agent/tools/incident_notes/` | Incident notes and shift reports, through the read-only MongoDB MCP server | `MCPClient` | `mongodb_tools.py`, `mcp_server.py`, `stdio_transport.py` |
| `agent/tools/preferences/` | How this user wants the answers displayed | `@tool(context=True)`, `agent.state` | `user_preference.py` |
| `database_setup/postgres/` | `robofleet-fleet-agent-db`: tables, fictional rows, and the two roles the agent logs in as | none | `setup_postgres.py`, `reader_role.py`, `writer_role.py`, `migrations/`, `seed/` |
| `database_setup/mongodb/` | `robofleet-fleet-agent-mongo-db`: the incident notes and their read-only user | none | `setup_mongodb.py`, `collections.py`, `demo_documents.py` |
| `evals/` | Calls the running agent over HTTP like the dashboard and grades the answers without an LLM judge | none | `run_evaluation.py`, `graders.py`, `evals/fleet_eval.jsonl` |

Each Strands API in this table was checked in the installed package `strands-agents` 1.70.0: `strands/agent/agent.py` (`Agent`, `stream_async(invocation_state, limits, cancel_signal)`, `structured_output_model`), `strands/hooks/events.py` (`BeforeToolCallEvent.cancel_tool`, `AfterToolCallEvent`), `strands/types/agent.py` (`Limits`), `strands/retry/model_retry_strategy.py` (`ModelRetryStrategy`), and `strands/types/tools.py` (`invocation_state`), `ContextManager` and `Offload` (`strands/context_manager/`), the middleware row (`strands/middleware/stages.py`), the model-call events (`strands/hooks/events.py`), `agent.state` (`strands/types/json_dict.py`) and `ContextInjector` (`strands/vended_plugins/context_injector/plugin.py`).

## Source of truth

Verified at commit `0dcee384f0a73de7dc023e62045f121b1f911b17`:

- [`main.py`](../../apps/ai-agent/src/robofleet_fleet_agent/main.py), [`config/settings.py`](../../apps/ai-agent/src/robofleet_fleet_agent/config/settings.py), [`config/connection_urls.py`](../../apps/ai-agent/src/robofleet_fleet_agent/config/connection_urls.py), [`config/json_logs.py`](../../apps/ai-agent/src/robofleet_fleet_agent/config/json_logs.py)
- [`api/app.py`](../../apps/ai-agent/src/robofleet_fleet_agent/api/app.py), [`api/routes/ask_question.py`](../../apps/ai-agent/src/robofleet_fleet_agent/api/routes/ask_question.py), [`api/contract/chat_schemas.py`](../../apps/ai-agent/src/robofleet_fleet_agent/api/contract/chat_schemas.py)
- [`safety/refuse_robot_orders.py`](../../apps/ai-agent/src/robofleet_fleet_agent/safety/refuse_robot_orders.py), [`safety/fixed_answers.py`](../../apps/ai-agent/src/robofleet_fleet_agent/safety/fixed_answers.py)
- [`agent/build_agent.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/build_agent.py), [`agent/run_agent.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/run_agent.py), [`agent/limits.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/limits.py), [`agent/fleet_request.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/fleet_request.py)
- [`agent/prompts/instructions.md`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/prompts/instructions.md), [`agent/prompts/load_instructions.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/prompts/load_instructions.py), [`agent/prompts/tool_notes.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/prompts/tool_notes.py), [`agent/models/bedrock_model.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/models/bedrock_model.py), [`agent/retries/model_retries.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/retries/model_retries.py)
- [`agent/hooks/tool_guard.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/hooks/tool_guard.py), [`agent/hooks/tool_call_log.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/hooks/tool_call_log.py), [`agent/hooks/model_call_log.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/hooks/model_call_log.py), [`agent/middleware/failed_tool_calls.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/middleware/failed_tool_calls.py), [`agent/middleware/mcp_restart.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/middleware/mcp_restart.py), [`agent/middleware/display_preferences.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/middleware/display_preferences.py)
- [`agent/state/fleet_state.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/state/fleet_state.py), [`agent/state/update_state.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/state/update_state.py), [`agent/context/recent_messages.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/context/recent_messages.py), [`agent/context/question_context.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/context/question_context.py), [`agent/memory/conversation_memory.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/memory/conversation_memory.py), [`agent/tools/mark_as_data.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/tools/mark_as_data.py)
- [`agent/structured_output/fleet_answer.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/structured_output/fleet_answer.py), [`agent/structured_output/agent_answer.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/structured_output/agent_answer.py), [`agent/approval/pending_proposals.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/approval/pending_proposals.py), [`agent/approval/resume_agent.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/approval/resume_agent.py)
- [`agent/tools/tool_list.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/tools/tool_list.py), [`agent/tools/backend/`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/tools/backend/), [`agent/tools/maintenance/`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/tools/maintenance/), [`agent/tools/telemetry/`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/tools/telemetry/), [`agent/tools/incident_notes/`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/tools/incident_notes/), [`agent/tools/preferences/`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/tools/preferences/)
- [`database_setup/postgres/setup_postgres.py`](../../apps/ai-agent/src/robofleet_fleet_agent/database_setup/postgres/setup_postgres.py), [`database_setup/postgres/reader_role.py`](../../apps/ai-agent/src/robofleet_fleet_agent/database_setup/postgres/reader_role.py), [`database_setup/postgres/migrations/0001_maintenance_event.sql`](../../apps/ai-agent/src/robofleet_fleet_agent/database_setup/postgres/migrations/0001_maintenance_event.sql)
- [`evals/run_evaluation.py`](../../apps/ai-agent/src/robofleet_fleet_agent/evals/run_evaluation.py), [`evals/graders.py`](../../apps/ai-agent/src/robofleet_fleet_agent/evals/graders.py), [`evals/fleet_eval.jsonl`](../../apps/ai-agent/evals/fleet_eval.jsonl)
- [`apps/dashboard/src/assistant/chatApi.ts`](../../apps/dashboard/src/assistant/chatApi.ts)
- [`apps/ai-agent/README.md`](../../apps/ai-agent/README.md), [`apps/ai-agent/ARCHITECTURE.md`](../../apps/ai-agent/ARCHITECTURE.md), [ADR-0017](../architecture/adr/0017-strands-agents-on-bedrock.md)

## Status notes

- **Implemented:** every box and arrow above.
- **Implemented, not drawn:** the live progress route (`api/routes/ask_question_live.py`).
- **Not used, on purpose:** see [strands-concepts.md](../../apps/ai-agent/docs/strands-concepts.md#not-used-on-purpose).
- **Proposed:** deployment to Amazon Bedrock AgentCore, which ADR-0017 lists as "possible later (Phase 8)".

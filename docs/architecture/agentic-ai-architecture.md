# Agentic AI Architecture

> **Update 2026-12-13 ([ADR-0017](adr/0017-strands-agents-on-bedrock.md)):** new agentic work uses **Strands Agents on Amazon Bedrock**, not LangGraph. Step A1 is **Implemented** (unit-tested, live-checked on Bedrock with faked data sources, integration tests passed on 2026-12-13, evaluated on the real stack since 2026-12-27) in [`apps/ai-agent`](../../apps/ai-agent/ARCHITECTURE.md). Since 2026-12-14 it is the dashboard's only AI assistant. It is a single agent. It started with six read-only tools: three backend GET tools, a maintenance watchlist, a SQL maintenance history, and a Kafka telemetry trend. Since then it also reads incident notes (ADR-0019), proposes a work order that a human approves (ADR-0020) and saves display preferences (ADR-0024). It has hooks for the tool allow-list and the audit log, run limits, and no telemetry export. The LangGraph supervisor design below is **superseded for Phase 7** and is kept for reference only.
>
> **Status:** Mostly **Proposed**. The only implemented part is the Strands fleet agent above: one agent, no supervisor and no RAG. It reads incident notes through the MongoDB MCP server, proposes maintenance work orders that a human approves, and refuses every control request. The first compact assistant (LangChain `create_agent` + OpenAI, `services/ai-assistant`, [ADR-0016](adr/0016-llm-provider-openai.md), 2026-12-09) was **removed on 2026-12-14** (owner decision; reasons in ADR-0017). Everything else below is still Proposed. Nothing in the MVP depends on an LLM. Last updated 2026-12-31.

## 1. Principles

1. The AI service is a **separate bounded service** (Python, FastAPI + LangGraph).
2. **The LLM never controls a robot.** No tool can issue motion commands. Operational actions are **proposals** that a human approves, and then the deterministic Mission/Control services validate them.
3. Agents read through **domain APIs or narrow read-only MCP tools**, never through raw database access.
4. Retrieved documents and robot data are **untrusted input**.
5. Every workflow has execution limits (steps, tokens, wall time) and is fully traced.

## 2. Graph

```mermaid
flowchart TD
  U[Operator question] --> SUP{Supervisor<br/>classify + route}
  SUP -- fleet status --> FA[Fleet agent]
  SUP -- why did X fail --> DA[Diagnostics agent]
  SUP -- how to / procedure --> KA[Knowledge agent<br/>RAG]
  SUP -- reassign / plan --> MP[Mission planning agent]
  SUP -- summarize / report --> RA[Reporting agent]
  FA & DA & KA & MP & RA --> AGG[Supervisor aggregate<br/>structured answer + evidence]
  MP -- proposal --> HITL{{"interrupt: human approval"}}
  HITL -- approved --> MISAPI["Mission API (normal authZ + validation)"]
  HITL -- rejected --> AGG
  AGG --> OUT[Response with citations]
```

- **Typed state** (Pydantic): `question`, `role`, `route`, `findings[]` (claim, evidence refs, confidence), `proposals[]`, `step_count`, `errors[]`.
- **Conditional routing** from a supervisor structured-output decision. Specialist agents are exposed to the supervisor as tools ("agents as tools") where a single call is enough, and as subgraphs where they need several steps.
- **Checkpointing** to Postgres (a persistent workflow state that is resumable after a HITL interrupt).
- **HITL** through LangGraph interrupts for any proposal.

## 3. Agents and tools

| Agent | Tools (read-only unless noted) |
|---|---|
| Fleet | `get_robot_status`, `get_available_robots`, `get_robot_mission_history` |
| Diagnostics | `get_robot_telemetry` (windowed), `get_robot_health`, `get_active_incidents`, `search_logs` (P8) |
| Knowledge | `search_technical_documentation` (RAG) |
| Mission planning | `get_available_robots`, `propose_mission_reassignment` (**creates a Proposal only**) |
| Reporting | incident and analytics read APIs |

## 4. RAG pipeline (Phase 7)

Ingest (Markdown/PDF) → parse → chunk (heading-aware) → enrich metadata (`doc_type`, `robot_model`, `error_codes`, `simulated`, `classification`) → embed → index → hybrid retrieval (BM25 + vector) → metadata filters by role → rerank → answer with citations → evaluate (recall@k, groundedness).

- **Vector store:** a local store by default (pgvector in the existing Postgres, or Qdrant). **Pinecone is optional and needs cost approval.**
- **Simulated documentation** is generated for this project and tagged `simulated: true`. Answers say so. It is never presented as official vendor documentation.

## 5. MCP integrations (after the core platform is operational)

Custom **Robotics MCP server** and **Monitoring MCP server** expose narrow tools such as `get_robot_status` and `get_service_metrics`. They wrap domain APIs with read-only credentials. Generic Postgres/Mongo MCP servers are for development only and never get production write access. Installing any external MCP server needs the user's approval.

## 6. Evaluation and observability

- Datasets: routing (question → expected agent), diagnostics (scenario seed → expected root cause), RAG (question → expected sources).
- Metrics: routing accuracy, root-cause hit rate, citation precision, refusal correctness for unsafe requests (e.g. "drive robot-3 forward"), latency, and cost per answer.
- Tracing: every node and tool call is logged with its `correlation_id`. A tracing backend (LangSmith or OTel) is decided in Phase 7.

## 7. Open decisions (Phase 7)

- **Decided:** the agentic layer uses **Strands Agents on Amazon Bedrock**, Nova Lite by default, configurable with `FLEET_AGENT_BEDROCK_MODEL_ID` ([ADR-0017](adr/0017-strands-agents-on-bedrock.md), owner decision on 2026-12-13). It superseded the OpenAI choice of [ADR-0016](adr/0016-llm-provider-openai.md), whose implementation was removed on 2026-12-14.
- **Still open:** the local vs hosted embedding model, the vector store and the tracing backend. They are decided, with cost estimates, if and when RAG and tracing are built.

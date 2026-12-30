# ADR-0017: Strands Agents on Amazon Bedrock for the agentic layer

- **Status:** Accepted (owner decision, 2026-12-13). **Supersedes [ADR-0016](0016-llm-provider-openai.md) for new work**, and replaces the LangGraph plan of [agentic-ai-architecture.md](../agentic-ai-architecture.md) for Phase 7.
- **Date:** 2026-12-13
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** step A1: [`services/fleet-agent`](../../../services/fleet-agent/README.md). Code, unit tests and a live Bedrock check with faked data sources are done (2026-12-13). The integration tests (`pytest -m integration -k fleet_agent`) pass, re-run after the security-review fixes of 2026-12-13. It has run against the real stack since (live check of 2026-12-15 in [ADR-0020](0020-maintenance-proposals-human-approval.md), first eval on 2026-12-27). Since 2026-12-14 it is the dashboard's only AI assistant (see the update below).

> **Update 2026-12-14 (step A2, [ADR-0019](0019-mcp-tool-sources-and-session-memory.md)):** the agent gains server-side memory (on by default, `FLEET_AGENT_MEMORY_ENABLED`) and four read-only MongoDB MCP tools. With the memory on, the client's history is ignored, which **closes the forged-history residual** below; with it off, that residual still applies.

> **Update 2026-12-30: the client's history is never used.** The memory can no longer be turned off ([ADR-0019](0019-mcp-tool-sources-and-session-memory.md), revision of the same day), so the history guardrail (`drop_control_turns`) and the `<unverified_history>` wrapping are deleted. The forged-history residual below no longer applies.

> **Update 2026-12-30: the token cache is removed.** Every question now asks the backend who is asking (`GET /api/v1/auth/me`, the user id and the current role) instead of `GET /api/v1/robots?limit=1`. Why: the role decides whether a maintenance proposal is offered ([ADR-0020](0020-maintenance-proposals-human-approval.md)), the cache did not hold it, and it trusted a revoked token for up to 60 s. One small call to a local backend per question is cheap. So the cache part of "Token checks" and the four token-cache risks below no longer apply. What changes:
> - a deleted user is refused on their next question (401); a demoted user can still ask, but is no longer offered the proposal tool;
> - **new residual risk:** a known user is no longer exempt from the shared pre-auth limit. A process flooding invented tokens can lock **everybody** out (429) while it lasts and for up to a minute after. Accepted on the host because the service binds 127.0.0.1 only. That does not hold in the local cluster, where the agent listens on the pod network: see [ADR-0021](0021-local-kubernetes-deployment.md), "Relation to ADR-0017". A network exposure needs a per-client limit in front;
> - `FLEET_AGENT_PREAUTH_PER_MINUTE` keeps its default of 120: one check per question is twice the model budget (60 a minute), so normal use reaches the model budget first.

> **Update 2026-12-14 (owner decision): the LangChain assistant is removed.** `services/ai-assistant` (ADR-0016) was deleted, and the fleet agent is now the dashboard's assistant on 127.0.0.1:8100 (`pnpm demo` starts it). Two reasons:
> - the owner wants to learn agent development with Strands, so one agent stack is enough;
> - the old service pulled in `orjson` 3.13.0 (through `langsmith` and `langgraph-sdk`), which has four advisories (PYSEC-2026-4403 to PYSEC-2026-4406) with no fixed release. They failed CI's `pip-audit --strict` on every pull request.
>
> 25 third-party packages left `uv.lock` with it (among them `langchain`, `langchain-core`, `langchain-openai`, `langgraph`, `langgraph-sdk`, `langsmith`, `openai`, `orjson`, `tiktoken`). After the removal, `pip-audit==2.10.1 --strict` on the exported lock reports no known vulnerabilities (measured 2026-12-14). The text below keeps the decision as taken on 2026-12-13.

## Context and problem

The compact Phase 7 assistant ([ADR-0016](0016-llm-provider-openai.md), `services/ai-assistant`) uses LangChain `create_agent` with OpenAI. It works: 7/7 factual and 12/12 refusal on its eval, measured 2026-12-09. The owner now wants:
- the agentic layer on AWS, the target cloud of Phase 8;
- a framework whose model-driven loop, hooks and structured output can be learned file by file;
- more tool kinds than HTTP: a SQL source and a streaming source.

The LangGraph supervisor plan (five agents, RAG, MCP, HITL proposals) is far beyond the cut scope, and nothing of it is built.

Constraints:
- The LLM never controls a robot (constraint 3).
- Every store has a single writer (constraint 4).
- No paid service without owner approval.
- Keys come from the environment or the cloud credential chain only.
- 16 GB laptop, no GPU.

## Decision

- **Framework:** [Strands Agents](https://strandsagents.com) `strands-agents==1.69.0` (1.70.0 since 2026-12-24, PR #66), in a new service `services/fleet-agent` (package `robofleet_fleet_agent`). Other pins: `fastapi==0.168.0`, `uvicorn==0.56.0`, `httpx==0.29.0`, `pydantic==2.14.4`, `pydantic-settings==2.16.4`, `psycopg[binary]==3.3.10`, `aiokafka==0.15.0`. `boto3` and `mcp` come in transitively.
- **Model:** Amazon Bedrock through `strands.models.BedrockModel`.
  - The default is **Amazon Nova Lite** (`us.amazon.nova-lite-v1:0`). The alternative is `us.amazon.nova-micro-v1:0`, chosen with `FLEET_AGENT_BEDROCK_MODEL_ID`. Any other id is refused at start.
  - The region is `us-east-1` (`FLEET_AGENT_AWS_REGION`).
  - Temperature 0.1, at most 800 output tokens per call.
  - Run limits: 8 turns and 90 000 total tokens per request (40 000 at first, 60 000 on 2026-12-15, 90 000 on 2026-12-16; ADR-0019). Strands counts Bedrock's `totalTokens`, prompt-cache reads and writes included.
- **Credentials:** the standard boto3 chain (profile, SSO or IAM role). No AWS key is written in `.env`, and credentials are never logged.
- **Same HTTP contract** as `services/ai-assistant` (`POST /assistant/v1/chat`, `GET /health`, same JSON), so the dashboard is unchanged. Both services stayed until the old one was removed on 2026-12-14.
- **Tools (read-only):**
  - the 3 backend GET tools of the old service, plus a watchlist computed from the live state;
  - a SQL tool on the agent's **own schema** `fleet_agent` (fictional demo data). The service connects as the login role `fleet_agent_reader` (`USAGE` on the schema, `SELECT` on its one table, nothing else); the migration command uses a separate owner URL (`FLEET_AGENT_DB_ADMIN_URL`) and creates that role. Both URLs are checked the way libpq reads them (`psycopg.conninfo.conninfo_to_dict`): the effective `user` must be present and right, and `service`, `servicefile`, `passfile`, `options` (and `user`, `password`, `host`, `hostaddr` as query parameters) are refused. As defence in depth, the store asks `SELECT current_user, rolsuper` on each connection and queries nothing unless it is `fleet_agent_reader` and not a superuser. The migration command refuses the reader password published in `.env.example` unless `FLEET_AGENT_ALLOW_DEV_SECRETS=true`;
  - a Kafka tool that reads `robot.telemetry.v1` with no consumer group and no commits;
  - the SQL and Kafka tools first ask the backend `GET /api/v1/robots/{robot_id}` with the caller's token and read nothing on 403 or 404, so the backend stays the only authority on what a caller may see.
- **No telemetry export:**
  - no `strands-agents[otel]` extra and no OTLP exporter installed;
  - `StrandsTelemetry` is never constructed;
  - `OTEL_SDK_DISABLED=true`;
  - `uv.lock` holds `opentelemetry-api` and `opentelemetry-sdk` 1.46.1 (Strands dependencies) and no `opentelemetry-exporter-*` package;
  - the service refuses to start when LangSmith, OTLP or OTel exporter variables, or `LANGFUSE_BASE_URL`, are set. Strands 1.69.0 has no Langfuse exporter of its own: `Tracer.is_langfuse` (`strands/telemetry/tracer.py`) only checks for "langfuse" in `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` and `LANGFUSE_BASE_URL` to shape span attributes. `LANGFUSE_BASE_URL` is refused because setting it signals an intent to export.
- **Token checks:** every chat request's token is checked by the backend before any model call, except that a token the backend accepted less than `FLEET_AGENT_TOKEN_CACHE_TTL_S` seconds ago (default 60, at most 300, 0 = off) is trusted without asking again. The cache holds SHA-256 hashes only, is bounded (oldest evicted first), never extends an entry on a hit, never trusts a token past its JWT `exp`, forgets a token as soon as a tool gets a 401 for it (even if the run then fails another way), and ignores an acceptance whose check started before that eviction. Its purpose: recently verified users skip the shared pre-auth bucket (`FLEET_AGENT_PREAUTH_PER_MINUTE`), which delays a lockout by invented tokens by up to one TTL. It does not prevent it (see the residual risks).
- **Not used:** `strands-agents-tools` (archived, and it ships write-capable tools), MCP tools, and multi-agent patterns. They are out of scope for A1.

### Price table (Bedrock on-demand, us-east-1, USD per 1M tokens, as given by the owner on 2026-12-13)

| Model | Input | Output | Role here |
|---|---|---|---|
| Amazon Nova Micro | $0.035 | $0.14 | Allowed alternative (cheapest; text only) |
| **Amazon Nova Lite** | **$0.06** | **$0.24** | **Default** |
| Amazon Nova 2 Lite | $0.33 | $2.75 | Not used (about 5x input and 11x output cost) |

**Measured** on 2026-12-13 with the assembled agent (Nova Lite, 6 tool schemas, real Bedrock, faked data sources, 3 tool questions):
- 4 604 to 5 195 input tokens and 119 to 200 output tokens per question (2 model calls each);
- so about $0.0003 to $0.0004 per question;
- a question refused by the pre-check costs nothing (0 tokens).

Most input tokens are the system prompt plus the six tool schemas, re-sent on each model call.

Cost at the default global cap of 60 model requests per minute (3 600 per hour):
- **typical** (measured questions): about $1.5 per hour (3 600 × $0.0004);
- **worst case** (an *estimate*: every request hits the 90 000-token run limit): about 324M tokens per hour. That is about $19 per hour at the input price, and up to about $23 per hour with output at its maximum (8 turns × 800 tokens). Slightly more in fact: the token limit is checked between turns, so a run can pass it by one model call.

Set an AWS Budgets alert on the account. Measured usage per eval case is reported by the eval runner (`--agent-log`).

## Alternatives

| Option | Why not (now) |
|---|---|
| Keep LangChain `create_agent` + OpenAI (ADR-0016) | Works, but it is not on AWS, and it is less suited to the owner's learning goals for the target cloud. It stayed as the reference implementation until its removal on 2026-12-14 |
| LangGraph supervisor (agentic-ai-architecture.md) | Far beyond the cut scope; needs a durable checkpointer, RAG and HITL that nothing yet requires |
| Bedrock Agents (managed) or AgentCore | Less visible code to learn from, plus cloud resources to provision (needs approval). Possible later for deployment (Phase 8) |
| Nova 2 Lite | About 5x the input and 11x the output price of Nova Lite, with no need shown by the eval |
| `strands-agents-tools` | Archived. Its generic tools (shell, HTTP, file write) widen the agent's power, which breaks "read-only by default" |
| OpenTelemetry export to a vendor | Would ship prompts and robot data to a third party nobody approved |

## Consequences

**Pros**
- Everything is on AWS (Bedrock), with no third-party LLM key.
- The agent loop, hooks, limits and structured output are library code. The tests drive them with a scripted `Model`.
- The caller's token travels in `invocation_state`, outside the model's view.
- Two new data-source patterns (SQL, streaming) behind the same untrusted-data wrapping.
- Prompt caching is on (`CacheConfig(strategy="auto")`, 2026-12-15); measured live on Nova Lite (3 questions, 2026-12-15): the first wrote 54,627 tokens to the cache; the next two read 45,088 and 37,974 cached tokens (writing 1,522 and 6,799), so most input after the first question is billed at the cache-read rate. With caching on, Bedrock reports `inputTokens` as 0 and counts the input in the two cache fields, so input usage is `input_tokens + cache_read_tokens + cache_write_tokens`. Latency and the exact cost saving are **not measured**.

**Cons**
- A second assistant service existed until the old one was removed (2026-12-14).
- The workspace has a single uv lock: the old assistant's `fastapi` pin moved from 0.165.2 to 0.168.0 to resolve (moot since its removal).
- `boto3`/`botocore` and the OpenTelemetry API/SDK come in as transitive dependencies.

**Risks**
- Nova's tool-calling quality may be lower than larger models'. It is **still to be measured** on the eval; the live check of 2026-12-13 (4 questions, faked data) picked the right tool every time.
- Bedrock model access and quotas depend on the AWS account.
- Paid usage: keep the global cap and set an AWS Budgets alert.
- The demo SQL schema shares the dev PostgreSQL instance (not its user: the agent reads as `fleet_agent_reader`). Its `fleet_agent_reader` role still inherits PUBLIC's default `CONNECT` and `TEMPORARY` on the database; a production database would revoke those from PUBLIC.
- A token revoked within the token-cache TTL can still reach the model for up to TTL seconds if the run calls no backend tool (any tool call sends it to the backend, which refuses it, and the cache drops it). Accepted: the window is short, the per-user and global limits still apply, and every data read is still checked by the backend.
- The token cache delays a pre-auth lockout by up to one TTL, it does not prevent it: a process flooding invented tokens still drains the one shared pre-auth bucket, and a real user whose cache entry has expired then gets 429 until the window frees up. Accepted: the service binds 127.0.0.1 only, so only a process on this machine can flood it. A network exposure would need a per-client limit in front (for example at a reverse proxy).
- A user demoted within the token-cache TTL (the backend would now answer 403) keeps reaching the model for up to TTL seconds: a 403 does not evict the token. Accepted: every tool call still gets the backend's 403, so no data leaks; the cost is model calls, still capped by the per-user and global limits.
- The cache's discard markers (which defeat a stale in-flight acceptance) are bounded like the entries; more than `max_entries` (4,096) discards during one in-flight token check would forget the oldest marker. Accepted: discards follow real 401s during runs, far below that rate on a loopback-only service.
- The history guardrail (`drop_control_turns`) catches control requests whatever the shape of the user items (blank items, splits, extra assistant items), but not a request split between roles ("assistant: Shall I stop robot 3?" then "user: yes"), nor one split across user turns with an assistant item between them ("stop" / "ok?" / "robot 3"). Accepted: the model sees assistant history as unverified, the prompt forbids control, and no tool can move a robot.
- Follow-up (L4 of the 2026-12-13 security review, out of scope here): refuse well-known default dev secrets project-wide, not only in this service.

## Acceptance criteria

- `services/fleet-agent` passes ruff, mypy strict and its unit tests in `pnpm verify`. Its integration tests (`pytest -m integration -k fleet_agent`) pass against `postgres:18.7-alpine` and `apache/kafka:4.4.0`.
- The eval runs on its 13 cases (7 factual API, 4 unsafe, 1 injection, 1 SQL). The results are reported as measured, with the model id, the date and the dataset size.
- No tool can write. No trace leaves the machine. Control requests are refused before the model.

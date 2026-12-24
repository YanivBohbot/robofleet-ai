# Fleet agent: next features plan (single agent)

> **Status: Proposed (2026-12-17).** The **Strands upgrade** step is implemented (2026-12-24: PR #66 and #71), and **Live progress streaming** is implemented on its branch (ADR-0023, proxy and live checks pending); nothing else in this plan is built. Each step is its own PR. Each step starts only after the owner approves it. A new dependency, a live Bedrock call beyond the agreed checks, a new MCP server or an AWS resource each need their own approval. Scope: **one agent**. Graph, Swarm, agents-as-tools and A2A stay out (owner decision, 2026-12-17).

Sources checked on 2026-12-17:
- The installed package: `strands-agents` **1.69.0** (`.venv/Lib/site-packages/strands/`), `mcp` **2.3.0**. The module checked is named for each feature. Since 2026-12-24 the service runs **1.70.0** (Strands upgrade step).
- The official docs at [strandsagents.com](https://strandsagents.com/docs/user-guide/sdk/). Pages are linked in each section.
- PyPI: `strands-agents` **1.70.0** is the latest release (one minor version ahead of ours), and `strands-agents-evals` **1.14.0** is the latest evals release.

When the docs and the installed source disagree, the source wins. Every such case is written down below.

## 1. Objective

Make the fleet agent more useful and more instructive, without giving it more power.

Steps have names, not codes (owner request, 2026-12-17). The names are used in branches, PRs and chat.
- **More visible:** the dashboard shows what the agent is doing while it works (streaming).
- **More integrations:** two **official** MCP servers (owner decision, 2026-12-17: official servers only, none written by us): the remote AWS Knowledge server (a new transport, Streamable HTTP) and the Kubernetes MCP server in read-only mode (the agent can say whether the platform's own pods are healthy).
- **More Strands components:** context injection, model fallback, model-call hooks, agent state, the evals SDK. Then, behind cost or approval gates: local tracing, summarizing memory, Bedrock Guardrails.

The owner should finish this plan able to explain each Strands concept, and to point to the file that shows it.

## 2. Constraints (unchanged, from CLAUDE.md and ADR-0017/0019/0020/0021)

1. **An LLM never controls a robot.** No step adds a tool that commands anything. The only write is still the approved maintenance work order (ADR-0020).
2. **Tools read only.** Each new tool reads through the backend with the caller's token, or reads a source the agent owns. The token is never in the prompt, the schema or the logs.
3. **Single writer per store.** No step adds a store. The Kubernetes MCP server only reads the cluster, through a ServiceAccount whose Role grants `get`/`list` and nothing else.
4. **Untrusted data.** Every new tool result, MCP result, MCP resource and MCP prompt is wrapped as `<tool_data>` (escaped, capped). Tool arguments are validated. The tool guard allow-list gets each new name explicitly.
5. **No telemetry export** without an approved destination and an ADR (today the service refuses to start on tracing variables, ADR-0017).
6. **Cost.** Nova Lite by default, Nova Micro as the cheaper option. Unit tests use the scripted fake model (no AWS). Each live check is listed with its number of Bedrock calls and needs the owner's approval.
7. **Kubernetes.** The agent runs in the kind cluster (ADR-0021). Egress is 443 to public IPs only (NetworkPolicies, written but not enforced on the laptop). A step that adds a process, a port or an outside host updates the chart and the policies.

## 3. What is already used (no step needed)

The candidate list included some features that the agent already uses. They are listed here so no step rebuilds them.

| Feature | Where | Strands module (1.69.0) |
|---|---|---|
| [Structured output](https://strandsagents.com/docs/user-guide/sdk/agents/structured-output/) (`FleetAnswer`, forced tool choice) | `agents/answer.py`, `agents/fleet_assistant.py` | `strands/tools/structured_output/` |
| Prompt caching (`CacheConfig(strategy="auto")`) | `models/bedrock.py` | `strands/models/model.py`, `strands/models/bedrock.py` (docs page not re-checked for this plan) |
| Model retries (`ModelRetryStrategy`, [retry strategies](https://strandsagents.com/docs/user-guide/sdk/agents/retry-strategies/)) | `resilience/retry.py` | `strands/event_loop/_retry.py` |
| Run limits and cancellation (`Limits`, `cancel_signal`) | `resilience/limits.py` | `strands/types/agent.py`, `strands/agent/agent.py` |
| `ToolContext` and `invocation_state` (caller token) | `tools/`, `context/request_context.py` | `strands/types/tools.py` (docs page not checked for this plan) |
| [Interrupts](https://strandsagents.com/docs/user-guide/sdk/interrupts/) (proposal, then human approval) | `tools/sql/propose_maintenance.py`, `api/pipeline/approval.py` | `strands/interrupt.py`, `strands/types/interrupt.py` |
| Session memory (`SnapshotSessionManager`, `LocalFileStorage`) | `memory/conversation_memory.py` | `strands/session/snapshot_session_manager.py` |
| [Hooks](https://strandsagents.com/docs/user-guide/sdk/agents/hooks/) (`BeforeToolCallEvent`, `AfterToolCallEvent`) | `hooks/` | `strands/hooks/events.py` |
| [MCP client](https://strandsagents.com/docs/user-guide/sdk/tools/mcp-tools/) (stdio, `tool_filters`, `prefix`) | `tools/mcp/mongodb.py` | `strands/tools/mcp/mcp_client.py` |
| [Conversation manager](https://strandsagents.com/docs/user-guide/sdk/agents/conversation-management/) (`SlidingWindowConversationManager`) | `context/conversation.py` | `strands/agent/conversation_manager/sliding_window_conversation_manager.py` |
| **Concurrent tool execution** ([executors](https://strandsagents.com/docs/user-guide/sdk/tools/executors/)) | nothing to configure | `Agent.__init__` defaults to `ConcurrentToolExecutor()` (`strands/agent/agent.py`, line 618). Our agent passes no `tool_executor`, so independent tool calls of one turn already run concurrently. The tool guard's budget counts each call either way |

## 4. Candidates: keep, cut or defer

| Candidate | Decision | Reason |
|---|---|---|
| Streaming with `stream_async`, Server-Sent Events (SSE) to the dashboard | **Keep (live progress streaming)** | The most visible change. No extra Bedrock call: the same calls, another transport |
| Callback handlers | Cut | `callback_handler=None` stays. `stream_async` is the async path the docs give for servers ([async iterators](https://strandsagents.com/docs/user-guide/sdk/streaming/async-iterators/)) |
| Our own runbook MCP server (tools, resources, prompts) | **Cut** | Owner decision (2026-12-14, confirmed 2026-12-17): official MCP servers only, none written by us. `MCPClient` can still read prompts and resources of an official server (`list_prompts_sync`, `list_resources_sync`, `strands/tools/mcp/mcp_client.py`) |
| Filesystem MCP server for runbooks | Cut | A third-party server with write tools, for a job our own small server does with less surface |
| PostgreSQL MCP server (`@modelcontextprotocol/server-postgres`) | **Cut** | Archived and unmaintained; a SQL-injection report against its last npm version (0.6.2); its read-only check is on the SQL text. It would also replace our fixed, parameterized query with model-written SQL |
| AWS Knowledge MCP server (official, remote, `https://knowledge-mcp.global.api.aws`, Streamable HTTP, no auth, rate-limited; GA since 2025-10-01) | **Keep (AWS documentation search)** | Owner request (2026-12-17). Teaches the remote MCP transport (`streamablehttp_client`) next to our stdio one. Allowed by today's egress (443, public IP). Its results are outside documents: wrapped as `<tool_data>` like every tool result. A PyPI package with a similar name was yanked as "Not ours": only the official endpoint |
| Kubernetes MCP server (`containers/kubernetes-mcp-server`, maintained by the Red Hat containers team, `--read-only` flag) | **Keep (cluster health check)** | Reuses the K0–K6 work: a maintenance user can ask "is the telemetry worker running?". The real control is Kubernetes RBAC (a ServiceAccount with `get`/`list` on pods, deployments and events in the `robofleet` namespace, **never secrets**); `--read-only` and `tool_filters` are defence in depth. Repository, flag and tool names to verify against its README at the step start |
| Redis MCP server (official, `redis/mcp-redis`) | Cut | Has no read-only mode (its README says to use a Redis ACL), and the agent already reads live state through the backend with the caller's token. A direct Redis path would bypass the backend's role checks |
| Grafana MCP server (official, `grafana/mcp-grafana`) | Defer | Useful once Grafana exists (Phase 8, Proposed). No read-only flag: a read-only Grafana service account would be the control |
| More MongoDB MCP tools (`aggregate`) | Cut | Dropped on 2026-12-16 for the token budget (ADR-0019) |
| MCP elicitation (`elicitation_callback`) | Defer | Needs a human to answer in the middle of a tool call. Our HTTP request has nobody to ask. Our interrupt flow already covers human decisions |
| MCP tasks (`tasks_config`, long-running tools) | Cut | No tool of ours runs long enough |
| Interrupt extensions: an approval interrupt raised by a **hook** (`BeforeToolCallEvent` and `BeforeToolsEvent` are `_Interruptible`, `strands/hooks/events.py`, `strands/types/interrupt.py`) | Defer | Useful when a second write tool exists: one hook would require approval for every write tool, instead of code inside each tool. Today there is one write path, and it already interrupts ([interrupts](https://strandsagents.com/docs/user-guide/sdk/interrupts/)) |
| Interrupt extensions: an approval response that carries a human-edited `priority` or `summary` | Defer | Changes ADR-0020's trust model: the written row would contain human-edited input, not the model's proposal. Needs its own validation and an ADR-0020 amendment |
| `ContextInjector` plugin | **Keep (per-call context)** | Replaces our hand-made `CURRENT_FACTS_NOTE`. It renders text from a function before each model call and makes **no model call** (`strands/vended_plugins/context_injector/plugin.py`) ([context injector](https://strandsagents.com/docs/user-guide/sdk/plugins/context-injector/), [plugins](https://strandsagents.com/docs/user-guide/sdk/plugins/)) |
| `ModelRouter` fallback Nova Lite to Nova Micro | **Keep (model fallback)** | Both models are already approved. `from strands.models import ModelRouter`, default `FallbackStrategy`, `max_switches` (`strands/models/routing/router.py`) ([model routing](https://strandsagents.com/docs/user-guide/sdk/model-providers/model-routing/)) |
| More hooks: `BeforeModelCallEvent`, `AfterModelCallEvent`, `BeforeInvocationEvent`, `AfterInvocationEvent` | **Keep (model-call log and agent state)** | Per-call latency and tokens in the audit log. Free (`strands/hooks/events.py`) ([hooks](https://strandsagents.com/docs/user-guide/sdk/agents/hooks/)) |
| Agent state (`state=`, `agent.state`) | **Keep (model-call log and agent state)** | A small, typed, per-user value the snapshot keeps. Docs page not checked; source: `strands/agent/state.py` (`AgentState = JSONSerializableDict`) |
| Strands Evals SDK (`strands-agents-evals`) | **Keep (evals SDK)** | Official package from the Strands project (repo `strands-agents/evals`). Requires `strands-agents>=1.67.0`, so it fits 1.69.0 ([evals SDK](https://strandsagents.com/docs/user-guide/evals-sdk/)). Dev dependency only |
| OpenTelemetry traces and metrics, local only | Gated (local tracing) | Spans **capture the prompt and the answer by default** ([traces](https://strandsagents.com/docs/user-guide/sdk/observability-evaluation/traces/)). Needs an ADR amending ADR-0017 and an approved local destination |
| `SummarizingConversationManager` | Gated (summarizing memory) | One extra model call each time it summarizes. Could use Nova Micro through `aux_model` |
| Bedrock Guardrails (`guardrail_id`, `guardrail_version` on `BedrockModel`) | Gated (Guardrails in shadow mode) | Needs an AWS resource and has its own per-text price. The deterministic pre-check stays first ([guardrails](https://strandsagents.com/docs/user-guide/sdk/safety-security/guardrails/)) |
| Steering (`LLMSteeringHandler`), `GoalLoop` plugin | Cut | Extra model calls on every tool call or answer. Our tool guard already decides in code |
| HITL intervention (`strands/vended_interventions/hitl/`) | Cut | Our interrupt flow already does approval, with the backend's role check. Its risk classifier is an LLM call |
| Cedar authorization intervention | Defer | A good lesson (tool policies as code), but needs the `cedar` extra and duplicates the tool guard today. Revisit when a second write tool appears. Docs page not checked; source: `strands/vended_interventions/cedar/cedar_authorization.py` |
| `ContextOffloader`, `Todos`, `AgentSkills` plugins | Defer | Tool results are already capped. No runbook source today. Skills would overlap |
| Cost estimator plugin | Defer | Needs the `cost-estimator` extra (`genai-prices`). We already log `accumulated_usage` |
| Memory manager and the Bedrock Knowledge Base store | Defer | AWS resources and writes from the model into long-term memory |
| `background_tasks`, `checkpointing`, `sandbox`, `bidi` (voice) | Cut | No use case here. A sandbox runs code: never for this agent |
| `context_manager` (the new context API) | Defer | The docs say `conversation_manager` is deprecated and removed in 2.0.0 ([conversation management](https://strandsagents.com/docs/user-guide/sdk/agents/conversation-management/)). In 1.69.0, `agent.py` emits no warning for it; 1.70.0 does (`DeprecationWarning`). Source wins: migrate before 2.0, with the "Summarizing memory" step (owner decision, 2026-12-24) |
| Multi-agent (Graph, Swarm, agents-as-tools, A2A) | Out of scope | Owner decision, 2026-12-17 |
| Bedrock AgentCore (deploy, [deploy to AgentCore](https://strandsagents.com/docs/user-guide/sdk/deploy/deploy_to_bedrock_agentcore/)) | Defer | Creates AWS resources and costs money. The kind cluster is the deployment target (ADR-0021). `bedrock-agentcore` is not installed |

## 5. Steps

Each step is one PR. Size: S (a day or less), M (two or three days), L (a week). "Live" means calls to Amazon Bedrock with real credentials.

| Step | Size | What it adds | What the owner learns | Files affected | Acceptance tests | Bedrock cost / approval |
|---|---|---|---|---|---|---|
| **Strands upgrade** (Implemented 2026-12-24) | S | `strands-agents` 1.69.0 to **1.70.0** (to verify), `uv lock`, re-read the release notes. Re-check two notes: the interrupt-state issue on a cancelled resume (ARCHITECTURE.md, `end_tool_cycle`), and the `conversation_manager` deprecation | Reading a changelog against our code; pinning | `pyproject.toml`, `uv.lock`, `ARCHITECTURE.md`, `README.md` (version lines) | `pnpm verify` and `uv run pytest -m integration -k fleet_agent` pass unchanged | None. Approval: dependency change |
| **Live progress streaming** (Implemented on the branch 2026-12-24, ADR-0023; proxy and live checks pending) | L | A new route `POST /assistant/v1/chat/stream` (`text/event-stream`) using `agent.stream_async(...)`. Same pipeline before the stream starts: token, rate limits, body, backend check, pre-check, 409 while a proposal is pending. These stay normal HTTP statuses. Then an **allow-list** of public events, as in the official [browser guide](https://strandsagents.com/docs/user-guide/sdk/streaming/streaming-to-the-browser-guide/): `tool` (`started` / `succeeded` / `failed`, tool name and a per-run id, **never input or result**), a `: ping` comment every 15 s, and one `final` event built from the `AgentResult`, with the same body as today (`answer`, `refused`, `tools_used`, `needs_approval`). **Errors after the stream started** (the 200 and headers are already sent: a backend 401 or outage during a tool, a model error, the 30 s deadline) become a `final` event with `status: "error"` and the same problem `type`, `title` and `status` code the JSON route would have returned (401, 503, 504), then the stream closes. Headers `Cache-Control: no-cache, no-transform` and `X-Accel-Buffering: no`. A client disconnect sets the existing `cancel_signal`. The JSON `POST /chat` stays (eval runner, fallback), and so does `POST /chat/approve`. Dashboard: `fetch` with a stream reader that parses SSE (not `EventSource`: it sends GET only and cannot carry the Bearer header; a token in the URL would land in logs); a live "checking the fleet... / reading maintenance history..." line | Async iterators, the stream event shapes, SSE, proxy buffering, cooperative cancellation | `api/pipeline/chat_stream.py` (new), `api/contract/stream_events.py` (new), `api/app.py`, `agents/fleet_assistant.py` (a stream variant of the run), tests; `apps/frontend/src/assistant/chatApi.ts`, `AssistantPanel.tsx` and tests (the `frontend` agent); `infrastructure/helm/README.md` (timeout note); `README.md`, `ARCHITECTURE.md` | Unit, scripted fake model: event order; no tool input or result in any event; `final` equals the JSON route's body for the same script; disconnect cancels the run and **releases the per-user lock and the agent slot on every exit path** (the LLM budget is counted once and not refunded: the Bedrock calls were made, ADR-0023); the snapshot is saved once; a limit or deadline gives the fixed "incomplete" `final`, never partial text; **every mapping in `api/contract/error_mapping.py` has a stream equivalent** (a table test), and the dashboard handles a mid-stream 401 (asks the user to log in again) and 503/504 (shows the error, offers a retry). Through the Vite proxy and through NGF 2.9.2 in kind: events arrive before the end (check `nginx -T` for `proxy_buffering`; the ping keeps the 60 s `proxy_read_timeout` from firing). `security-reviewer` pass | No extra calls (transport only). Unit tests: none. One live check, about 3 questions, about 6 to 10 calls: approval |
| **AWS documentation search** (AWS Knowledge MCP) | S | The official remote server over Streamable HTTP (`MCPClient(lambda: streamablehttp_client(url))`, to verify in the Strands MCP page and `mcp` 2.3.0). `tool_filters` keeps **two tools**: search and read documentation (exact names to verify with `list_tools_sync`; the AWS docs show them as `aws___search_documentation` and `aws___read_documentation`). `prefix="aws_docs"`. Opened once in the lifespan; if the endpoint is down at start, the agent starts without these tools and logs it. The system prompt says when to use them: questions about AWS services the platform uses (Bedrock, Nova limits, EKS later), never fleet facts | Remote vs local MCP transport; third-party content as untrusted data; rate limits | `tools/mcp/aws_knowledge.py` (new), `hooks/tool_guard.py` (allow-list), `hooks/mcp_result_wrapper.py`, `api/app.py`, `config/settings.py` (an on/off flag, the URL fixed in code), chart (egress already allows public 443: document the new host), docs | Unit with a fake MCP client: results wrapped and capped; a rate-limit or timeout becomes a data error, never a 500; the tool guard refuses any other tool of the server. Measure the spec size added to every call (MongoDB's three tools cost about 6,300 characters) | Spec tokens on every call (measured). One live check, about 3 questions: approval. The endpoint itself is free and needs no AWS account |
| **Cluster health check** (Kubernetes MCP, read-only) | M | The official `kubernetes-mcp-server` binary run over stdio with `--read-only`, `tool_filters` limited to listing pods and events in one namespace (tool names to verify). In the cluster: a dedicated ServiceAccount and a Role with `get`/`list` on `pods`, `deployments`, `events` in `robofleet` only (no `secrets`, no `pods/exec`, no `pods/log` in this step). On the host (demo): off by default, uses the current kubeconfig context only if it is `kind-robofleet`. **Only maintenance and admin callers** get the tool (role from the backend check, not from the model) | Kubernetes RBAC as the real boundary; why a tool flag is not a security control; MCP servers as a sidecar process | `tools/mcp/kubernetes.py` (new), `hooks/tool_guard.py` (allow-list and role gate), `api/app.py`, `Dockerfile` (the binary, pinned by version and checksum), chart: `serviceaccount`, `role`, `rolebinding` (new), a NetworkPolicy egress rule to the API server (today's 443 rule excludes private ranges, so the in-cluster API at `10.96.0.1` is blocked), docs | Unit: the gate refuses viewer and operator; results wrapped. In kind: `kubectl auth can-i` proves the ServiceAccount cannot read secrets, exec or delete; the agent answers "is the telemetry worker running?" from the pod list. `security-reviewer` pass | Spec tokens (measured). One live check, about 3 questions: approval. New binary dependency: approval |
| **Per-call context** | S | `ContextInjector` (`strands/vended_plugins/context_injector/`) replaces `CURRENT_FACTS_NOTE`: before each model call it adds the current UTC time and the "remembered answers are not current facts" note, as an `injected` block | Plugins; just-in-time context vs the system prompt; why the note is needed (eval cases r01/r02) | `agents/fleet_assistant.py`, `context/` (the render function), tests, `ARCHITECTURE.md` | Unit: the block is present on every model call, after a restore too; no extra model call (fake model counts calls). The injected block **stays in the conversation**, so with the snapshot it is saved with each turn: test that blocks do not pile up across restored turns, or document the cost to the 20-message window. Render a value **fixed per run** (the run's start time, not the time of each model call), so the latest user message does not change between tool rounds and the prompt cache still hits; assert the cache-read counts in the fake-model test | None in tests. Re-run eval cases r01/r02 live (about 4 calls): approval |
| **Model fallback** | S | `ModelRouter(models=[nova_lite, nova_micro], max_switches=1)` as the agent's model. Both models built by `models/bedrock.py` with the same limits and cache config | Routing strategies; how fallback combines with retries (`ModelRetryStrategy` retries the same model; the router switches after a failure round, to verify in `strands/models/routing/`) | `models/bedrock.py`, `models/router.py` (new), `agents/fleet_assistant.py`, `config/settings.py` (an on/off flag), tests | Unit with two fake models: the first throttles, the second answers; `max_switches` stops a loop; the request log records which model answered. The candidates must be stateless (docs) | None in tests. A live check needs a forced failure: probably skipped |
| **Model-call log and agent state** | S | A hook on `BeforeModelCallEvent` / `AfterModelCallEvent` that logs per-call latency, tokens and stop reason (no text). `agent.state` keeps `last_robot_id`, set **only by code** after the backend confirmed the robot exists (never from model text), so "and its battery?" resolves without a guess; the snapshot persists it | The full hook lifecycle; agent state vs conversation; what may enter state | `hooks/model_calls.py` (new), `tools/api/*.py` (state write after a 200), `context/` (the injector reads it), tests | Unit: one log line per model call, no prompt or answer text; state survives a restore; a 403/404 robot never enters state; state is per user | None |
| **Evals SDK** | M | `strands-agents-evals` 1.14.0 (to verify) as a **dev** dependency. Port `evals/fleet_eval.jsonl` and `fleet_proposal_eval.jsonl` to `Case` / `Experiment`. Start with **code-based** checks (expected tool used, refusal, injection text not obeyed). `OutputEvaluator` (an LLM judge with a rubric) only on a small subset | Datasets, trajectories, deterministic vs LLM-judged scoring | `evals/` (runner), `pyproject.toml` (dev group), `uv.lock`, `README.md` (the Eval section) | The runner runs against the scripted fake model in CI with no AWS. Class names other than `Case`, `Experiment`, `OutputEvaluator` and `eval_task` are **unverified** in the docs: check the package source after install. Check the package pulls no OTel exporter | The live run: N cases times about 2 to 4 calls each, plus one judge call per judged case. Approval of the case count before the run |
| **Local tracing** (gated) | M | First the console exporter (`StrandsTelemetry().setup_console_exporter()`, no new dependency) behind an off-by-default, **dev-only** flag that the chart never sets. The console is an export too: spans carry prompts, answers and tool results by default, and on stdout they would land in the pod logs, breaking the README promise that logs never carry text. So the content-off or redaction gate applies to it as well. Then, if approved, Jaeger (`jaegertracing/all-in-one`, pinned, bound to 127.0.0.1) with the `otel` extra (`opentelemetry-exporter-otlp-proto-http`). Content capture must be off or redacted before any export | Spans, the agent / model / tool span tree, metrics | `main.py`, `config/settings.py`, `docs/architecture/adr/00xx-local-agent-tracing.md` (new), compose or chart for Jaeger | The service still refuses unknown exporter variables; only the approved local endpoint is accepted; no prompt or token in any span attribute (a test reads the spans) | None. Approval: ADR + destination + new dependency |
| **Summarizing memory** (gated) | S | `SummarizingConversationManager(preserve_recent_messages=..., summary_ratio=...)` with `aux_model` set to Nova Micro, in place of the sliding window, so long conversations keep a summary instead of losing old turns. **Also the place to migrate from the deprecated `conversation_manager` to `context_manager`** (deprecated in 1.70.0, removed in 2.0.0; kept until then by owner decision, 2026-12-24): the new API trims by tokens and utilization, not by message count, so the ADR-0019 window must be re-decided | Summarization vs truncation; auxiliary models | `context/conversation.py`, `agents/fleet_assistant.py`, tests | Unit with fake models: the summary call goes to the auxiliary model; a summary is wrapped as unverified history (it is model text). If `context_manager` is used: a snapshot saved under today's sliding window is restored without error (the docs warn it can raise `ValueError`), or is reset with a logged reason | One extra Micro call per summary. Approval |
| **Guardrails in shadow mode** (gated) | M | Shadow mode first: a hook calls `ApplyGuardrail` and logs "would block" without changing anything (the docs' pattern). Then, if useful, `guardrail_id` / `guardrail_version` on `BedrockModel`, `stop_reason == "guardrail_intervened"` mapped to a fixed refusal | Managed guardrails vs our deterministic pre-check | `hooks/guardrail_shadow.py` (new), `models/bedrock.py`, settings | Unit with a fake Bedrock client; the pre-check still runs first; no streamed text exists to retract (the streaming step sends no answer text) | A guardrail resource in AWS and a per-text-unit price: approval |

## 6. Recommended order

1. **Strands upgrade** (small, removes a known issue before new work).
2. **Live progress streaming** (the most visible change, rich in lessons, no extra Bedrock cost).
3. **AWS documentation search** (first official MCP server added: the remote transport).
4. **Cluster health check** (second official MCP server: Kubernetes RBAC as the boundary).
5. **Per-call context**, then **model fallback** (small, one Strands concept each).
6. **Model-call log and agent state**.
7. **Evals SDK** (then run the evals live once, with approval).
8. Gated, only if the owner approves each: **local tracing**, **summarizing memory**, **Guardrails in shadow mode**. AgentCore stays deferred.

```mermaid
flowchart LR
  ui["Dashboard<br/>fetch + SSE reader"] -->|"POST /assistant/v1/chat/stream<br/>Bearer token"| gw["Gateway / Vite proxy<br/>no buffering"]
  gw --> api["api/pipeline/chat_stream.py<br/>same checks, then stream"]
  api -->|"stream_async"| agent["Agent<br/>tools, MCP, hooks, memory"]
  agent -->|"allow-listed events only:<br/>tool status, ping, final"| api
  agent --> mcp1["MongoDB MCP<br/>(existing)"]
  agent --> mcp2["AWS Knowledge MCP<br/>(remote, official)"]
  agent --> mcp3["Kubernetes MCP<br/>(read-only, official)"]
```

## 7. Risks

| Risk | Where | Mitigation |
|---|---|---|
| The final answer is the `FleetAnswer` tool's input, not model text. `data` events may carry little or nothing, and the reply arrives as partial tool-input JSON | Live progress streaming | The step streams **status and the final event only**. Streaming the answer text token by token is a separate decision with its own ADR: it breaks the rule "never a partial model text" (ARCHITECTURE.md) and would show text a later guardrail might block |
| A proxy buffers the stream (NGF, Vite), so nothing arrives until the end | Live progress streaming | `X-Accel-Buffering: no`, no compression on `text/event-stream`, pings; measured in kind with `nginx -T` and a timed client |
| A disconnect leaves the per-user lock, the agent slot or a half-saved snapshot | Live progress streaming | `cancel_signal` plus `finally` blocks; tests for each exit path |
| A tool name or tool input leaks through a stream event | Live progress streaming | An explicit allow-list mapper, never `json.dumps(event)`; a test scans every event |
| Prompt injection through AWS documentation pages or Kubernetes object fields (labels, event messages) | AWS documentation search, cluster health check | Same wrapping as MongoDB results; no write tool exists for an injected instruction to call |
| Each new MCP server adds tokens to every model call | AWS documentation search, cluster health check | Measure the spec size in the PR; keep two tools at most; drop a tool if the budget breaks (as with `aggregate`) |
| `ModelRouter` and `ModelRetryStrategy` retry each other and multiply calls | Model fallback | `max_switches=1`; a test counts calls; the global LLM budget still applies |
| State written from model text (a robot id the caller may not see) | Model-call log and agent state | Only code writes state, after a backend 200 with the caller's token |
| Eval runs cost more than expected | Evals SDK | Code-based checks first; judge on a subset; case count approved before the run |
| Spans carry prompts and answers | Local tracing | Content capture off or redacted; local destination only; ADR |
| The docs describe a newer SDK than the one installed | all | Each step checks the installed source first and notes the module; the Strands upgrade first |
| NetworkPolicies are not enforced on the laptop | AWS documentation search, cluster health check | The AWS host is documented; the API-server rule is written and reviewed, but its effect stays untested until a CNI that enforces policies is used |
| The Kubernetes tool reveals platform internals (pod names, images, restart counts) | Cluster health check | Maintenance and admin callers only; one namespace; no secrets, logs or exec |

## 8. ADRs needed

- **Live progress streaming:** a short ADR, or an ADR-0017 amendment: a streaming route, the event allow-list, the "no answer text in the stream" rule, and the NGF buffering behaviour.
- **AWS documentation search** and **cluster health check:** amend ADR-0019 (MCP tool sources): two more official MCP servers, a remote transport, and the Kubernetes RBAC boundary. ADR-0021 gets a line for the new ServiceAccount and egress rule.
- **Model fallback:** a line in ADR-0017 (model choice): a fallback order inside the two approved models.
- **Local tracing:** a new ADR, amending ADR-0017's refuse-to-start rule.
- **Guardrails in shadow mode:** a new ADR only if Guardrails are later enforced.
- None for the Strands upgrade, per-call context, the model-call log and the evals SDK (documented in README and ARCHITECTURE).

## 9. New dependencies (versions to verify on PyPI or npm when the step starts)

| Package | Step | Version | Why |
|---|---|---|---|
| `strands-agents` | Strands upgrade | 1.70.0 (installed 2026-12-24, PR #66) | Upgrade from 1.69.0 |
| `mcp` | AWS documentation search | 2.3.0 (already installed) | Its Streamable HTTP client. No new dependency |
| `kubernetes-mcp-server` binary | Cluster health check | to verify (release page), pinned with a checksum in the Dockerfile | The official Kubernetes MCP server |
| `strands-agents-evals` | Evals SDK | 1.14.0 (to verify), dev group only | The official evals SDK. Pulls `rich`, `tenacity`, `pyyaml` and OTel API/SDK (no exporter in its core list) |
| `strands-agents[otel]` (`opentelemetry-exporter-otlp-proto-http`) | Local tracing, gated | to verify | Only if a local Jaeger is approved. The console exporter needs nothing new |
| Jaeger image `jaegertracing/all-in-one` | Local tracing, gated | to verify, pinned | Local trace viewer |
| None | Live progress streaming, per-call context, model fallback, model-call log, summarizing memory, Guardrails | | Built into `strands-agents` (Guardrails also need an AWS guardrail resource) |

## 10. Cost summary

- Unit tests and CI: no Bedrock call at all (scripted fake model).
- Streaming, per-call context, model fallback and the model-call log: no extra call per question. The two MCP servers add tool-spec tokens to every call (measured in their PRs). Only short live checks, each listed above and approved first.
- Per question, Nova Lite: a run is capped at 8 turns and 90k tokens; a typical question is a few thousand tokens. At Nova Lite list prices (to verify on the Bedrock pricing page) that is well under one US cent.
- Extra calls per question appear only in summarizing memory (one Micro call per summary) and in the evals' judge calls. Guardrails add a separate guardrail price.

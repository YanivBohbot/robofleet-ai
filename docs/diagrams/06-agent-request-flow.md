# 06. Fleet agent: the path of one question

> **Status: Implemented** (`apps/ai-agent`, checked at commit `0dcee38`). The diagram follows the code order in `api/routes/ask_question.py`, not a simplified order.

A chat question goes through 18 steps. The cheap checks come first: token shape, the per-token limit, the body, and then the backend, which says who is asking before any money is spent on the model. A deterministic guardrail refuses robot-control requests before the model sees them. Only then does a new Strands `Agent` run the Bedrock loop: model call, `ToolGuard` hook, read-only tool, `tool_data` wrapping, repeated until the model calls `FleetAnswer`. Red boxes are checks: the tag shows the HTTP status a check answers when it stops the request. Step 14 is the exception, because it cancels only one tool call and the run goes on.

![Fleet agent request flow](06-agent-request-flow.svg)

Interactive version (dark/light theme, source links on every step): [06-agent-request-flow.html](06-agent-request-flow.html).

## Mermaid version

```mermaid
flowchart TD
    caller["Dashboard or curl: POST /assistant/v1/chat + Bearer token"]
    s1["1. Token shape"]
    s2["2. Per-token rate limit"]
    s3["3. Body check, 30 s deadline starts"]
    s4["4. Pre-auth limit, one shared bucket"]
    s5["5. Backend says who asks: GET /api/v1/auth/me"]
    s6["6. Per-user rate limit"]
    s7{"7. Control request? deterministic pre-check"}
    s8["8. AWS credentials found at startup?"]
    s9["9. Global model budget"]
    s10["10. Wait for the user's turn: one run at a time per user"]
    s11["11. Wait for an agent slot, 4 at once"]
    s12["12. New Strands Agent with this user's memory: token in invocation_state, 8 turns, 90k tokens"]
    s13["13. Bedrock model call: Nova Lite"]
    s14["14. ToolGuard hook: allow-list and 6-call budget"]
    s15["15. Read-only tool: SQL and Kafka tools ask GET /robots/id first"]
    s16["16. Wrap the result as tool_data"]
    s17["17. FleetAnswer structured output"]
    s18["18. 200: answer, refused, tools_used, correlation_id"]

    x401a["401 + WWW-Authenticate"]
    x429a["429 + Retry-After"]
    x413["413 or 422"]
    x429b["429"]
    x5["401, 403 or 503"]
    x429c["429"]
    xref["200 refused=true, fixed answer, no model call"]
    x503["503 llm_not_configured"]
    x429d["429"]
    x409["409: a proposal waits for a decision"]
    xrun["401 or 503: agent.cancel"]
    xend["limit: fixed incomplete answer; deadline 504; model error 503"]

    caller --> s1
    s1 -- "ok" --> s2
    s1 -- "bad shape" --> x401a
    s2 -- "ok" --> s3
    s2 -- "over limit" --> x429a
    s3 -- "ok" --> s4
    s3 -- "too large or invalid" --> x413
    s4 -- "ok" --> s5
    s4 -- "over limit" --> x429b
    s5 -- "accepted" --> s6
    s5 -- "refused or backend down" --> x5
    s6 -- "ok" --> s7
    s6 -- "over limit" --> x429c
    s7 -- "yes" --> xref
    s7 -- "no" --> s8
    s8 -- "no credentials" --> x503
    s8 -- "ok" --> s9
    s9 -- "over budget" --> x429d
    s9 -- "ok" --> s10
    s10 --> s11
    s11 --> s12
    s12 -- "proposal waiting" --> x409
    s12 -- "ok" --> s13
    s13 -- "toolUse" --> s14
    s14 -- "allowed" --> s15
    s14 -- "cancel_tool: error result to the model" --> s13
    s15 -- "401 or outage" --> xrun
    s15 --> s16
    s16 -- "next turn, 8 max" --> s13
    s13 -- "calls FleetAnswer" --> s17
    s17 --> s18
    s17 -- "no FleetAnswer" --> xend
```

## How to read it

- **HTTP stop points** (RFC 9457 problem details, never internal error text):
  - 401: bad token shape (1), or token refused by the backend (5, or by a tool during the run, 15). Comes with `WWW-Authenticate: Bearer`.
  - 429: per token (2), pre-auth (4), per user (6), global model budget (9). Comes with `Retry-After`.
  - 413 or 422: body too large or invalid (3).
  - 403: the token is valid but the backend refuses its role (5).
  - 409: a maintenance proposal waits for this user's decision (12).
  - 503: backend down (5, 15), no AWS credentials (8), a Bedrock or model error during the run (13, 17).
  - 504: the 30 s deadline, which starts at step 3, or the agent's own deadline 2 s before it.
  - 500: any unexpected error, with a generic body (`respond_and_log`, `api/routes/shared_steps.py`).
  - uvicorn also answers a plain-text 503 by itself past 32 open connections (`main.py`); this is not drawn.
- **200 answers that are not normal answers:**
  - the pre-check refusal (7), `refused=true`, with no Bedrock call and no cost;
  - the fixed "could not finish" answer when a turn, token or structured-output limit ends the run (17);
  - a provider-side refusal (`guardrail_intervened`, `content_filtered`), mapped to the fixed refusal.
- **Soft stops inside the run** (the model gets an error result and the run goes on):
  - a tool outside the allow-list, or past the 6-call budget, is cancelled by `ToolGuard` with `BeforeToolCallEvent.cancel_tool` (14);
  - a robot the caller may not see (403) or that does not exist (404): the SQL or Kafka tool reads nothing (15);
  - a network error, a timeout or a 5xx of the backend is tried once more for a read-only tool, and stops the run only if it fails again (15; not drawn, `agent/middleware/failed_tool_calls.py`);
  - a database or Kafka outage: the tool answers "unavailable right now" as data (15).
- **Order note:** this order comes from the code. The per-token limit (2) runs before the body is read and before the deadline. The user's memory is restored when step 12 builds the agent, once their turn (10) and the slot (11) are taken. The history the client sends is never read.

## Source of truth

Verified at commit `0dcee384f0a73de7dc023e62045f121b1f911b17`:

- [`api/routes/ask_question.py`](../../apps/ai-agent/src/robofleet_fleet_agent/api/routes/ask_question.py): the order of the steps, `answer_question`; [`api/routes/shared_steps.py`](../../apps/ai-agent/src/robofleet_fleet_agent/api/routes/shared_steps.py): the deadline, the budget, the slot; [`api/security/access_check.py`](../../apps/ai-agent/src/robofleet_fleet_agent/api/security/access_check.py): `check_token`, `check_user`; [`api/contract/exception_to_http_error.py`](../../apps/ai-agent/src/robofleet_fleet_agent/api/contract/exception_to_http_error.py): the error mapping
- [`api/app.py`](../../apps/ai-agent/src/robofleet_fleet_agent/api/app.py): the route; [`api/request_log.py`](../../apps/ai-agent/src/robofleet_fleet_agent/api/request_log.py): the log line; [`api/shared_resources.py`](../../apps/ai-agent/src/robofleet_fleet_agent/api/shared_resources.py): AWS credentials at startup
- [`api/security/bearer_token.py`](../../apps/ai-agent/src/robofleet_fleet_agent/api/security/bearer_token.py), [`api/contract/chat_schemas.py`](../../apps/ai-agent/src/robofleet_fleet_agent/api/contract/chat_schemas.py), [`api/security/rate_limits.py`](../../apps/ai-agent/src/robofleet_fleet_agent/api/security/rate_limits.py), [`api/contract/http_errors.py`](../../apps/ai-agent/src/robofleet_fleet_agent/api/contract/http_errors.py)
- [`config/settings.py`](../../apps/ai-agent/src/robofleet_fleet_agent/config/settings.py): default limits (10, 120, 60 per minute; 4 runs)
- [`safety/refuse_robot_orders.py`](../../apps/ai-agent/src/robofleet_fleet_agent/safety/refuse_robot_orders.py): `is_control_request`
- [`agent/memory/conversation_memory.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/memory/conversation_memory.py), [`agent/fleet_request.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/fleet_request.py), [`agent/tools/mark_as_data.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/tools/mark_as_data.py)
- [`agent/run_agent.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/run_agent.py), [`agent/structured_output/agent_answer.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/structured_output/agent_answer.py)
- [`agent/models/bedrock_model.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/models/bedrock_model.py), [`agent/limits.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/limits.py)
- [`agent/hooks/tool_guard.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/hooks/tool_guard.py), [`agent/hooks/tool_call_log.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/hooks/tool_call_log.py)
- [`agent/tools/backend/robot_access.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/tools/backend/robot_access.py), [`agent/middleware/failed_tool_calls.py`](../../apps/ai-agent/src/robofleet_fleet_agent/agent/middleware/failed_tool_calls.py) (since 2026-12-25; it replaced `tools/backend/backend_failure.py`), [`config/id_formats.py`](../../apps/ai-agent/src/robofleet_fleet_agent/config/id_formats.py)
- [`apps/ai-agent/ARCHITECTURE.md`](../../apps/ai-agent/ARCHITECTURE.md), [ADR-0017](../architecture/adr/0017-strands-agents-on-bedrock.md)

## Status notes

- **Implemented:** every step. The results of the eval are in the [service README](../../apps/ai-agent/README.md#eval).
- **Implemented, not drawn:** the tools of the MongoDB server, the maintenance proposal and its approval ([diagram 10](10-fleet-agent-approval-flow.svg)), the live progress route, which goes through the same steps.
- **Proposed:** deployment to Amazon Bedrock AgentCore.

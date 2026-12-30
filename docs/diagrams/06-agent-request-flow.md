# 06. Fleet agent: the path of one question

> **Status: Implemented** (step A1, `services/fleet-agent`, commit `d205db3`). The diagram follows the code order in `api/routes/question.py`, not a simplified order.
>
> **Changed on 2026-12-30:** step 4 (the token cache) no longer exists, step 6 asks `GET /api/v1/auth/me` (the user and their role), and step 11 no longer cleans the client's history: it is never read. The Mermaid version is up to date; the picture and the interactive version still show the old steps.

A chat question goes through 18 steps, numbered 1 to 19 without 4. The cheap checks come first: token shape, the per-token limit, the body, and then the backend token check, done before any money is spent on the model. A deterministic guardrail refuses robot-control requests before the model sees them. Only then does a new Strands `Agent` run the Bedrock loop: model call, `ToolGuard` hook, read-only tool, `tool_data` wrapping, repeated until the model calls `FleetAnswer`. Red boxes are checks: the tag shows the HTTP status a check answers when it stops the request. Step 15 is the exception, because it cancels only one tool call and the run goes on.

![Fleet agent request flow](06-agent-request-flow.svg)

Interactive version (dark/light theme, source links on every step): [06-agent-request-flow.html](06-agent-request-flow.html).

## Mermaid version

```mermaid
flowchart TD
    caller["Dashboard or curl: POST /assistant/v1/chat + Bearer token"]
    s1["1. Token shape"]
    s2["2. Per-token rate limit"]
    s3["3. Body check, 30 s deadline starts"]
    s5["5. Pre-auth limit, one shared bucket"]
    s6["6. Backend says who asks: GET /api/v1/auth/me"]
    s7["7. Per-user rate limit"]
    s8{"8. Control request? deterministic pre-check"}
    s9["9. AWS credentials found at startup?"]
    s10["10. Global model budget"]
    s11["11. The user's own memory: the client history is never read"]
    s12["12. Wait for an agent slot, 4 at once"]
    s13["13. New Strands Agent: token in invocation_state, 8 turns, 40k tokens"]
    s14["14. Bedrock model call: Nova Lite"]
    s15["15. ToolGuard hook: allow-list and 6-call budget"]
    s16["16. Read-only tool: SQL and Kafka tools ask GET /robots/id first"]
    s17["17. Wrap the result as tool_data"]
    s18["18. FleetAnswer structured output"]
    s19["19. 200: answer, refused, tools_used, correlation_id"]

    x401a["401 + WWW-Authenticate"]
    x429a["429 + Retry-After"]
    x413["413 or 422"]
    x429b["429"]
    x6["401, 403 or 503"]
    x429c["429"]
    xref["200 refused=true, fixed answer, no model call"]
    x503["503 llm_not_configured"]
    x429d["429"]
    xrun["401 or 503: agent.cancel"]
    xend["limit: fixed incomplete answer; deadline 504; model error 503"]

    caller --> s1
    s1 -- "ok" --> s2
    s1 -- "bad shape" --> x401a
    s2 -- "ok" --> s3
    s2 -- "over limit" --> x429a
    s3 -- "ok" --> s5
    s3 -- "too large or invalid" --> x413
    s5 -- "ok" --> s6
    s5 -- "over limit" --> x429b
    s6 -- "accepted" --> s7
    s6 -- "refused or backend down" --> x6
    s7 -- "ok" --> s8
    s7 -- "over limit" --> x429c
    s8 -- "yes" --> xref
    s8 -- "no" --> s9
    s9 -- "no credentials" --> x503
    s9 -- "ok" --> s10
    s10 -- "over budget" --> x429d
    s10 -- "ok" --> s11
    s11 --> s12
    s12 --> s13
    s13 --> s14
    s14 -- "toolUse" --> s15
    s15 -- "allowed" --> s16
    s15 -- "cancel_tool: error result to the model" --> s14
    s16 -- "401 or outage" --> xrun
    s16 --> s17
    s17 -- "next turn, 8 max" --> s14
    s14 -- "calls FleetAnswer" --> s18
    s18 --> s19
    s18 -- "no FleetAnswer" --> xend
```

## How to read it

- **HTTP stop points** (RFC 9457 problem details, never internal error text):
  - 401: bad token shape (1), or token refused by the backend (6, or by a tool during the run, 16). Comes with `WWW-Authenticate: Bearer`.
  - 429: per token (2), pre-auth (5), per user (7), global model budget (10). Comes with `Retry-After`.
  - 413 or 422: body too large or invalid (3).
  - 403: the token is valid but the backend refuses its role (6).
  - 503: backend down (6, 16), no AWS credentials (9), a Bedrock or model error during the run (14, 18).
  - 504: the 30 s deadline, which starts at step 3, or the agent's own deadline 2 s before it.
  - 500: any unexpected error, with a generic body (`api/request_log.py`).
  - uvicorn also answers a plain-text 503 by itself past 32 open connections (`main.py`); this is not drawn.
- **200 answers that are not normal answers:**
  - the pre-check refusal (8), `refused=true`, with no Bedrock call and no cost;
  - the fixed "could not finish" answer when a turn, token or structured-output limit ends the run (18);
  - a provider-side refusal (`guardrail_intervened`, `content_filtered`), mapped to the fixed refusal.
- **Soft stops inside the run** (the model gets an error result and the run goes on):
  - a tool outside the allow-list, or past the 6-call budget, is cancelled by `ToolGuard` with `BeforeToolCallEvent.cancel_tool` (15);
  - a robot the caller may not see (403) or that does not exist (404): the SQL or Kafka tool reads nothing (16);
  - a network error, a timeout or a 5xx of the backend is tried once more for a read-only tool, and stops the run only if it fails again (16; not drawn, `middleware/backend_errors.py`);
  - a database or Kafka outage: the tool answers "unavailable right now" as data (16).
- **Order note:** this order comes from the code. The per-token limit (2) runs before the body is read and before the deadline. The memory (11) is restored when step 13 builds the agent, once the user's turn and the slot (12) are taken.

## Source of truth

Verified at commit `d205db3631f0cad18d2d68fd0aca14bd6e8eec70` (file paths updated after the `api/` reorganizations of 2026-12-16 and 2026-12-30):

- [`api/routes/question.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/routes/question.py): the order of the steps, `answer_question`; [`api/routes/shared_steps.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/routes/shared_steps.py): the deadline, the budget, the slot; [`api/security/access_check.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/security/access_check.py): `check_token`, `check_user`; [`api/contract/error_mapping.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/contract/error_mapping.py): the error mapping
- [`api/app.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/app.py): the route; [`api/request_log.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/request_log.py): generic 500, the log line; [`api/resources.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/resources.py): AWS credentials at startup
- [`api/security/bearer_token.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/security/bearer_token.py), [`api/contract/schemas.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/contract/schemas.py), [`api/security/rate_limits.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/security/rate_limits.py), [`api/contract/problems.py`](../../services/fleet-agent/src/robofleet_fleet_agent/api/contract/problems.py)
- [`config/settings.py`](../../services/fleet-agent/src/robofleet_fleet_agent/config/settings.py): default limits (10, 120, 60 per minute; 4 runs)
- [`guardrails/refusal.py`](../../services/fleet-agent/src/robofleet_fleet_agent/guardrails/refusal.py): `is_control_request`
- [`context/conversation.py`](../../services/fleet-agent/src/robofleet_fleet_agent/context/conversation.py), [`context/request_context.py`](../../services/fleet-agent/src/robofleet_fleet_agent/context/request_context.py), [`context/tool_data.py`](../../services/fleet-agent/src/robofleet_fleet_agent/context/tool_data.py)
- [`agents/run_agent.py`](../../services/fleet-agent/src/robofleet_fleet_agent/agents/run_agent.py), [`agents/answer.py`](../../services/fleet-agent/src/robofleet_fleet_agent/agents/answer.py)
- [`models/bedrock.py`](../../services/fleet-agent/src/robofleet_fleet_agent/models/bedrock.py), [`resilience/limits.py`](../../services/fleet-agent/src/robofleet_fleet_agent/resilience/limits.py), [`resilience/retry.py`](../../services/fleet-agent/src/robofleet_fleet_agent/resilience/retry.py)
- [`hooks/tool_guard.py`](../../services/fleet-agent/src/robofleet_fleet_agent/hooks/tool_guard.py), [`hooks/audit_log.py`](../../services/fleet-agent/src/robofleet_fleet_agent/hooks/audit_log.py)
- [`tools/backend/robot_access.py`](../../services/fleet-agent/src/robofleet_fleet_agent/tools/backend/robot_access.py), [`middleware/backend_errors.py`](../../services/fleet-agent/src/robofleet_fleet_agent/middleware/backend_errors.py) (since 2026-12-25; it replaced `tools/backend/backend_failure.py`), [`tools/validation.py`](../../services/fleet-agent/src/robofleet_fleet_agent/tools/validation.py)
- [`services/fleet-agent/ARCHITECTURE.md`](../../services/fleet-agent/ARCHITECTURE.md), [ADR-0017](../architecture/adr/0017-strands-agents-on-bedrock.md)

## Status notes

- **Implemented:** every step drawn here (step A1, 2026-12-13). Unit and integration tests pass according to the service README. The eval ran against the full local stack on 2026-12-27; the results are in that README.
- **Proposed, not drawn:** MCP tools and persistent memory (step A2), a maintenance copilot whose proposals need human approval (step B), and deployment to Amazon Bedrock AgentCore. None of them is in this request path.

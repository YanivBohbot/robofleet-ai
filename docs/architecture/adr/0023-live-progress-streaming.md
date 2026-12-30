# ADR-0023: Live progress streaming for the fleet agent (SSE, allow-listed events)

- **Status:** Proposed (written with the "Live progress streaming" step, 2026-12-24). The owner approved implementing the step; acceptance of this record is the owner's.
- **Date:** 2026-12-24
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:**
  - **Implemented (merged 2026-12-24, PR #72); the dashboard uses it, and falls back to the JSON route.** That covers `POST /assistant/v1/chat/stream` in `apps/ai-agent` (`api/routes/ask_question_live.py`, `api/contract/stream_events.py`, the run in `agent/`) and the dashboard client in `apps/dashboard/src/assistant/`, with unit tests.
  - **Pending:** a timed check through the Vite proxy, `nginx -T` and a timed check through NGINX Gateway Fabric in kind, and the live Bedrock check (about 3 questions, owner approval).
- **Related:** [ADR-0017](0017-strands-agents-on-bedrock.md) (the agent), [ADR-0019](0019-mcp-tool-sources-and-session-memory.md) (memory and the per-user lock), [ADR-0020](0020-maintenance-proposals-human-approval.md) (proposals and the approval route), [ADR-0021](0021-local-kubernetes-deployment.md) (the Gateway and its timeouts), [ADR-0010](0010-realtime-websocket-fanout.md) (WebSocket reserved for the fleet fan-out)

## Context and problem

A question to the assistant takes 5 to 30 s, and until now the dashboard showed nothing until the end. The answer is not free model text: it is the input of the `FleetAnswer` structured-output tool. Streaming tokens would therefore only produce partial JSON.

The JSON route's guarantees must still hold:
- a real HTTP status for every failure before the run;
- one log line per request;
- the per-user lock and the agent slot (ADR-0019);
- the 409 while a proposal is pending (ADR-0020);
- no token, tool input or tool result ever reaching the browser.

## Decision

1. **A new route, `POST /assistant/v1/chat/stream`.**
   - It takes the same body and Bearer token as `POST /chat`.
   - It runs the same `answer_question` (`api/routes/ask_question.py`), with an `on_event` callback and a caller-owned `cancel_signal`.
   - The run happens in a background task, linked to the response by a queue.
   - `POST /chat` (the eval runner, and the fallback) and `POST /chat/approve` stay JSON only.
2. **When the stream opens.** The SSE response starts at the first event `Agent.stream_async` yields. Everything before that point is the JSON route's normal answer, with its status and headers:
   - 401, 403, 413, 422, 429 and 503;
   - a 504 while waiting for a slot;
   - the 409 for a pending proposal;
   - the control pre-check refusal, as a JSON 200.

   Clients branch on `Content-Type`.
3. **An allow-list of events.** These are the only things that ever reach the browser:
   - `event: tool`, with `data: {"id": "tool-N", "name": <allow-listed tool>, "status": "started" | "succeeded" | "failed"}`. The id is a per-run counter. Input, result, Strands' `toolUseId`, `FleetAnswer` and names the model invents are never sent.
   - a `: ping` comment every 15 s;
   - exactly one `event: final`, after which the stream closes.

   An explicit mapper builds every event (`contract/stream_events.py`). It never serialises a Strands event: those events carry the invocation state, and so the caller's token. The tool allow-list comes from one helper, `allowed_tool_names`, with the same rule the agent uses. A `started` tool may have no end event, for example when interrupted or cancelled; `final` closes it.
4. **No answer text in the stream.**
   - On success, `final` is the JSON route's 200 body: `answer`, `refused`, `tools_used`, `correlation_id`, `needs_approval`, `decision_outcome`.
   - There are no text deltas and no partial answers. A limit gives the same fixed "incomplete" answer as `/chat`.
   - Streaming answer text would need its own ADR: it would break "never a partial model text", and the browser could show text that a later check would have refused.
5. **Errors after the 200.**
   - `final` is `{"status": "error", "problem": <the problem details /chat would return>}`, with the same `type`, `title` and `status`:
     - 401 when the token is refused during a tool;
     - 503 when the backend, the model or the memory is down;
     - 504 for the 30 s deadline;
     - 500 for an unexpected error.
   - A table test covers every entry of `exception_to_http_error.py`.
   - The request log line records the real status.
   - The client handles a nested 401 like any 401 (the session ends) and treats a 503 or 504 as retryable.
6. **Disconnect and cancellation.**
   - If the client leaves before `final`, the response sets `cancel_signal`. Strands stops at its next checkpoint, ends the invocation and saves the snapshot once.
   - The route itself never cancels the task. The lock, the slot and the deadline are released inside the task, on every exit path, and the log outcome is `client_disconnected`.
   - The 30 s deadline shares the signal, and `expired` is true only if its timer fired first.
   - The outer `asyncio.timeout` can still hard-cancel a run whose Bedrock call ignores the cooperative signal. This was already true of `/chat`.
   - The LLM budget count is not refunded, because the Bedrock calls were made.
   - A POST is never replayed: there is no SSE `id` or `retry`, and no automatic reconnect.
7. **404 fallback.**
   - The dashboard falls back to `POST /chat` only when the stream route answers 404, which means an older agent. The chat pipeline has no 404 path, so a 404 means the agent never ran.
   - It never falls back on any other status: that would run the question twice.
   - The dashboard warns in the console when the fallback triggers, so a gateway misroute does not silently turn streaming off.
8. **Transport and proxies.**
   - Headers: `Content-Type: text/event-stream`, `Cache-Control: no-cache, no-transform`, `X-Accel-Buffering: no`, `X-Correlation-Id`. No hop may compress `text/event-stream`.
   - The browser uses `fetch` with a stream reader. `EventSource` only does GET, so the token would have to go in the URL, and from there into logs.
   - Vite passes `/assistant` through its http-proxy.
   - In kind, the existing NGF `PathPrefix /assistant` route covers the path. Its 60 s `proxy_read_timeout` stays above the 30 s deadline, and the ping is only a keep-alive and margin. Nothing is sent while a run waits for the lock or a slot, which happens before the stream opens.
   - The per-hop checks stay pending (see Implementation).

## Alternatives considered

- **FastAPI's native SSE (`EventSourceResponse`, fastapi 0.168.3):** rejected, for three reasons:
  - the 200 is fixed before the pipeline checks run, so there is no real 401, 409 or 429;
  - the generator runs in a task group that is hard-cancelled at teardown;
  - it sends `no-cache` without `no-transform`.
- **`EventSource`:** rejected. It only does GET and cannot send the Bearer header.
- **WebSocket:** rejected. ADR-0010 reserves it for the fleet fan-out, it would need a new auth handshake, and it is two-way for a one-way need.
- **Polling a run id:** rejected. It needs a run store, which is new state with its own writer.
- **Token-by-token text:** rejected, see decision 4.
- **Letting the run finish after a disconnect, as `/chat` does:** rejected. It costs Bedrock calls for an answer nobody reads.
- **A third-party SSE library (sse-starlette):** rejected. It is a new dependency for about 20 lines.

## Consequences

**Pros:**
- Visible progress at no extra Bedrock cost.
- One code path for the checks, the errors and the log line.
- Cooperative cancellation saves cost.
- No new dependency.

**Cons:**
- Proxies and HTTP metrics see a 200 for errors after the stream opened; only the log line and `final` carry the real status.
- `WWW-Authenticate` and `Retry-After` are not available inside `final`.
- Nothing is sent while waiting for the lock or a slot.
- The client must handle two content types.

**Risks:**
- Cancelled turns now happen on every navigation away from a running question, and they are saved to memory. Strands 1.70 adds a placeholder tool result (`"Tool execution cancelled"`, status `error`) on cancel, and a test checks that the restored history pairs every `toolUse` with a `toolResult`. The follow-up question then makes two user turns in a row (the tool result, then the text). `BedrockModel._separate_tool_result_turns` (`strands/models/bedrock.py`) inserts a neutral assistant turn between them, but only for a model id after Bedrock has refused such a request once, so on Nova Lite the first such request may fail once before Strands adapts. This was already possible after a deadline mid-tool on `/chat`. The live check includes one disconnect case to measure it. *(Since 2026-12-25 the agent adds that neutral turn itself when it restores the memory: ADR-0019.)*
- A proxy that buffers or compresses would hide the progress. Each hop has to be measured.
- Disconnect detection depends on the ASGI spec version. uvicorn reports 2.3, where Starlette notices a disconnect at once; at 2.4 it would wait for the next failed send, up to the ping interval.
- In-process task tracking works for one process only, the same limit as ADR-0019.

## Acceptance criteria

- **Unit tests on the branch:**
  - event order and headers;
  - `final` equal to the JSON body;
  - no input, result, text or token in any event;
  - a limit gives the fixed incomplete answer;
  - the deadline gives a 504 `final`;
  - the ping;
  - one log line per request;
  - pre-stream answers identical to `/chat`;
  - a streamed proposal, then 409, then a decision;
  - the error table;
  - disconnect at ASGI 2.3 and 2.4 frees the lock and the slot, saves once and logs `client_disconnected`;
  - the route cancelled before the stream opens;
  - the budget counted once;
  - the restored history is well-formed after a mid-tool disconnect;
  - the SSE parser and the dashboard stream tests.
- **Pending:**
  - Vite: a timed client, and the browser's abort reaching the agent;
  - kind/NGF: `nginx -T` and a timed client, with the result recorded in ADR-0021 and `infrastructure/helm/README.md`;
  - the live check: about 3 questions, about 6 to 10 Nova Lite calls, owner approval.

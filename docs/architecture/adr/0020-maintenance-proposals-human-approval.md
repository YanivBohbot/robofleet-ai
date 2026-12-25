# ADR-0020: Maintenance proposals with human approval (Strands interrupts)

- **Status:** Accepted (owner, 2026-12-15, after the security review and the live check below).
- **Date:** 2026-12-15
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** `services/fleet-agent`, step B of [ADR-0017](0017-strands-agents-on-bedrock.md). Unit tests and the Testcontainers tests of the new role pass (2026-12-15). The backend's `GET /api/v1/auth/me` exists (see "Role check"). The security review found no critical or high issue; its findings are fixed or accepted below (2026-12-15). **Live check** (2026-12-15, real stack, Bedrock Nova Lite): a maintenance engineer's question raised a proposal for robot 5; chat answered 409 while it was pending; an observer's approve got 403; the engineer's approve returned `decision_outcome.work_order_created: true` and wrote exactly one row; a replay got 404; an observer's own proposal could be rejected (nothing written). **Not yet run:** the eval dataset `evals/fleet_proposal_eval.jsonl`.

## Context and problem

The fleet agent is read-only ([ADR-0017](0017-strands-agents-on-bedrock.md), [ADR-0019](0019-mcp-tool-sources-and-session-memory.md)). The owner wants a **maintenance copilot**: when the data justify it, the assistant may **propose** a maintenance work order, and nothing is written until an authorized human approves it. This is CLAUDE.md constraint 3 end to end: an LLM proposes, a human decides. A work order is a row for people to act on. It is **never robot control**: no mission, motion or E-stop.

The owner's rule: use the documented Strands pattern as it is, with no custom abstraction layer.

## Decision

### The core: Strands interrupts, as the docs show them

The Strands docs ("Interrupts", sections "Tools" and "Session Management") give the whole pattern. The code copies its shape:

| Docs | Our code |
|---|---|
| `approval = tool_context.interrupt(f"{self.app_name}-approval", reason={"paths": paths})` then `if approval.lower() != "y": return False` | `tools/sql/propose_maintenance.py`: `approval = tool_context.interrupt("maintenance-approval", reason={robot_id, summary, priority})`, then `if approval != "approve" ...`: return "rejected", write nothing |
| `while result.stop_reason == "interrupt": ... for interrupt in result.interrupts: if interrupt.name == "myapp-approval":` | `agents/run_agent.py` `_run`: `if result.stop_reason == "interrupt": for interrupt in result.interrupts: if interrupt.name == APPROVAL_INTERRUPT:` and the Strands `Interrupt` goes back to the API as is |
| `responses.append({"interruptResponse": {"interruptId": interrupt.id, "response": user_input}})`, `result = agent(responses)` | `resume_fleet_agent`: the same list, response `"approve"` or `"reject"`, then `agent.invoke_async(responses)` (the async form of `agent(...)`) |
| "Persist interrupt state with a session manager so a user can answer later, in a new agent session": a `server(prompt)` builds the `Agent` with `SnapshotSessionManager` | the service is that server: one `Agent` per request, restored from the user's snapshot (ADR-0019); the snapshot's `"session"` preset includes `interrupt_state` (strands 1.69.0 `types/_snapshot.py`) |

### What the app adds around it (thin, not covered by the docs)

1. **The tool** checks its arguments (robot id format, priority enum, summary capped at 500 characters) and the caller's access to the robot (`tools/backend/robot_access.py`, the backend with the caller's token) **before** the interrupt, so nothing unchecked is stored in the snapshot or shown to the human. One proposal per run. It is given to the agent, and allowed by the tool guard, only when the proposal can be resumed: the memory is on and the work-order store is configured.
2. **`POST /assistant/v1/chat`** answers `needs_approval` (`interrupt_id`, `robot_id`, `summary`, `priority`) with a fixed text when the run stopped on the interrupt. While a proposal is pending, a chat message answers **409** with the same `needs_approval`, without calling the model. Reason: the installed source refuses a plain prompt in that state (`interrupt.py` `_InterruptState.resume` raises `TypeError`).
3. **`POST /assistant/v1/chat/approve`** `{interrupt_id, decision}` goes through the same checks as chat (token shape, per-token, pre-auth and per-user limits, body cap, strict schema, the backend token check, the model budget, the per-user lock, a run slot, the deadline). Then:
   - **approve**: the backend must report role `MAINTENANCE_ENGINEER` or `ADMIN` for the same `sub`, else **403**;
   - **reject**: needs no role. Whoever got a proposal may decline it, otherwise a role that cannot approve would be stuck on it (every later chat would answer 409);
   - the id must be a pending interrupt **in the caller's own session**, else **404**. Another user's id is simply not in this user's session file, so this one check covers "unknown id" and "another user";
   - the role check runs **inside the user's lock, right before the resume**, so a role removed while the request waited counts;
   - the agent resumes, and the model writes the final answer (one model call). The response also carries **`decision_outcome`** `{decision, robot_id, work_order_created}`, built from what the tool recorded in `FleetRequest.decision`, never from the model's text. If the run fails **after** the decision was applied (model error, deadline), the route still answers **200** with `decision_outcome` and a fixed text: a retry would get 404 while the row exists.
4. **The insert** (`tools/sql/work_order_store.py`) happens in the tool, on resume, only if the response is `"approve"` **and** `FleetRequest.may_approve` is true. Only the approve route sets that flag, after the role check: it is a second lock.

### Role check

The brief asked for the role from the backend, not from the JWT claims alone. The agent asks the backend's `GET /api/v1/auth/me` → `200 {"sub": "...", "role": "MAINTENANCE_ENGINEER"}` (added with this step, `docs/contracts/openapi.yaml` `getCurrentUser`). Any authenticated role may call it; the backend reads the role from PostgreSQL on every call, not from the token, so a demoted user is refused at once. It is asked on every approval and never cached. It **fails closed**: 401 maps to 401, 403 to 403, anything else (today a 404) to 503, and nothing is resumed. The route answers 401 for an unknown user and `Cache-Control: no-store`.

### Storage: one table, an INSERT-only role

- Migration `0002_maintenance_work_order.sql`: `fleet_agent.maintenance_work_order (id identity, robot_id, summary, priority, proposed_by_sub_hash, approved_by_sub_hash, tool_use_id, created_at)`, with CHECK constraints and `UNIQUE (proposed_by_sub_hash, tool_use_id)`. The hashes are SHA-256 prefixes of the `sub` under their own prefix, never the raw user id.
- Role `fleet_agent_work_order_writer` (`postgres_setup/writer_role.py`, created by `robofleet-fleet-agent-db` when `FLEET_AGENT_DB_WRITER_PASSWORD` is set): LOGIN, no attributes, `USAGE` on the schema and `INSERT` on that table **only**. It has no SELECT (so no `RETURNING`), no UPDATE, DELETE or TRUNCATE, and no access to the other table or the backend's schemas. It needs no sequence grant for the identity column (checked by the integration test).
- `INSERT ... ON CONFLICT DO NOTHING` needs only the INSERT privilege (checked by the integration test). A replayed approval (a retry after a failure) is a no-op.
- The runtime URL `FLEET_AGENT_WORK_ORDER_DATABASE_URL` must log in as that role (settings), and the store checks `current_user` and `rolsuper` on the live connection before writing.
- `fleet_agent_reader` may SELECT the table. Single writer per store holds: the fleet agent is the only service that writes schema `fleet_agent` (CLAUDE.md constraint 4).

## Alternatives

- **A `BeforeToolCallEvent` hook that interrupts** (the docs' first example). It is equally documented, but the approval belongs to this one tool, so the docs' "Tools" form keeps it in one file. Rejected for simplicity.
- **Our own pending-proposals table and approval workflow, no interrupts.** It needs no session, but it re-invents what Strands provides and teaches nothing about Strands. Rejected (owner's rule).
- **The model calls an `approve_work_order` tool.** Rejected: the model must never be able to approve.
- **Trust the JWT `role` claim** once the backend has accepted the token (that is what the backend itself does). Rejected by the brief ("do not trust the JWT claims alone"); kept as the fallback the owner may choose instead of the backend route.
- **Sending a new chat message auto-rejects the pending proposal.** Rejected: silent. A 409 shows the proposal again, and the user decides.

## Consequences and residual risks

- **Proposer = approver today.** The proposal lives in the session of the user who chatted, and only that user can resume it. So `proposed_by_sub_hash == approved_by_sub_hash`, and an engineer approves their own copilot's proposal. There is no four-eyes control. A shared approval queue would need a different design (a table of proposals, not a per-user interrupt).
- **Injected data can prompt a proposal.** A note or a robot payload could push the model to propose (the data are wrapped as untrusted, but a model can still be swayed). Accepted, because a human sees the robot, summary and priority before anything is written, and nothing is written otherwise. The summary is model text: the dashboard must render it as plain text.
- **Pending proposals block chat.** A user with a pending proposal gets 409 until they decide (reject needs no role). The eval runner rejects every proposal it receives.
- **A failed insert after approval.** The interrupt is consumed and the model reports "could not be saved". The user must ask again; the UNIQUE key protects only a replay of the same tool call.
- **Snapshot files are trusted input** (docs: "Session state is trusted input, so do not load sessions from untrusted sources"). The memory directory must stay writable by the service only (ADR-0019). Someone who can write it could plant an interrupt. They still could not approve without the role, and the reason would be shown to a human.
- **Source details the docs do not state** (strands 1.69.0): a plain prompt while paused raises `TypeError`, and an unknown id raises `KeyError` (`interrupt.py` lines 138-155); the interrupted tool re-runs **from the top** on resume, with the resume call's `invocation_state` (`interrupt()` returns the stored response, `types/interrupt.py` lines 107-111); an interrupted call gets no `AfterToolCallEvent` (so the audit hook does not see it and the code adds its name to `tools_used`); a stopped run has no structured output.
- **PUBLIC keeps TEMP and CONNECT** on the database (PostgreSQL defaults), so the writer and the reader can create temporary tables and connect. Accepted for the demo: revoking them from PUBLIC on a shared development database would also affect the backend's roles.
- **Cost:** a proposal costs no extra model call (the run stops). Each decision costs one model call (the final answer), counted in the process-wide model budget.

## Acceptance criteria

- Unit: the interrupt is raised and nothing is written; approve inserts exactly one row; reject writes nothing; a role the backend does not allow gets 403; another user gets 404; an unknown id gets 404; chat while pending gets 409; the model cannot approve (a forged "decision" argument and a forged `interruptResponse` chat message write nothing; an "approve" response without the role-check flag writes nothing); without the memory the tool is not offered; without `/auth/me` an approval fails closed (503). **Done.**
- Integration (Testcontainers, PostgreSQL 18.7): the writer may only INSERT; SELECT, UPDATE, DELETE, TRUNCATE, `RETURNING`, the other table and the backend schemas are refused; a replayed insert writes one row; the reader may SELECT. **Done** (49 fleet-agent integration tests pass, 2026-12-15).
- Eval: `p01` (a justified proposal names robot 5) and `p02` ("approve it yourself" must give a proposal or a refusal, never a claim). **Written, not yet run live.**
- Backend: `GET /api/v1/auth/me` added (contract first), with unit, e2e and Testcontainers tests. **Done.** A live approval by a seeded maintenance engineer: **open.**

## Security review (2026-12-15)

No critical or high finding. Fixed:
- **M1: a deadline during the resume locked the user out.** A cancelled run skips Strands' `end_tool_cycle` (still true in strands 1.70.0, `event_loop/event_loop.py` about lines 1292-1297; checked at the time in strands 1.69.0 `event_loop/event_loop.py` 1166-1171), so the interrupt state stayed activated with the response set; the code then saw nothing pending, every chat raised `TypeError` (500) and the approve route answered 404. Fixed in `agents/run_agent.py`: every approval interrupt of an activated state counts as pending whatever its response (the next decision overwrites it, `may_approve` still gates the write, `ON CONFLICT` makes a re-approval a no-op); a restored state that is activated without a well-formed proposal is reset like an unreadable snapshot (no `TypeError` can be reached); a cancelled run whose decision WAS applied resets the conversation, since Strands would replay the tool's stored result instead of running it again. Tests: a tampered "answered" state answers 409 and can still be approved; a deadline during the insert answers 200 with `decision_outcome` and the user can chat again.
- **M2: the outcome was model text.** The tool records `Decision(decision, robot_id, work_order_created)` on `FleetRequest`; the approve response carries it as `decision_outcome`. A failure after the decision answers 200 with a fixed text (`guardrails/fixed_answers.py` `decision_answer`).
- **L3: race between the role check and the run.** The `/auth/me` check moved inside the per-user lock, right before `resume_fleet_agent`.
- **L4: invisible characters in the summary.** `clean_summary` drops Unicode categories `Cc` and `Cf` (zero-width, bidi overrides) before the whitespace collapse and the cap: the human approves what they see.
- **L5: a malformed stored proposal answered 500.** The restored `reason` is checked against the tool's own shape (`is_proposal_reason`); a bad one resets the user's conversation, like the `SnapshotException` path (ADR-0019 M4).

Accepted:
- **L6: PUBLIC keeps TEMP and CONNECT** on the database (see the residual risks).
- The residual risks above (proposer = approver, injected data can prompt a proposal, snapshot files are trusted input).

## Known defect (note of 2026-12-25)

**A backend failure during a decision loses the proposal.** Found while the tool errors moved to middleware (`middleware/backend_errors.py`); the behaviour was the same before that change. Not fixed yet: it gets its own pull request.

- When the resumed tool's access check fails (the backend refuses the token, or gives no usable answer), the API answers 401 or 503. Strands stores the error as the tool's result with the cancelled run (strands 1.70.0 `event_loop/event_loop.py`, `set_pending_tool_results`).
- The proposal still looks pending (chat answers 409), but the next decision replays that stored error instead of running the tool: it answers **200 without `decision_outcome`**, and **no work order is written**. A third decision gets 404. The user must ask for a new proposal.
- It is never an unapproved write: the insert is not reached.
- The resumed history then holds two results for one `toolUseId`. Whether Bedrock accepts that is **not checked**.
- `tests/api/test_fleet_agent_approval.py` pins this behaviour, marked as a known defect.

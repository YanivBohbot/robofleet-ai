# ADR-0020: Maintenance proposals with human approval (Strands interrupts)

- **Status:** Accepted (owner, 2026-12-15, after the security review and the live check below).
- **Date:** 2026-12-15
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** `services/fleet-agent`, step B of [ADR-0017](0017-strands-agents-on-bedrock.md). Unit tests and the Testcontainers tests of the new role pass (2026-12-15). The backend's `GET /api/v1/auth/me` exists (see "Role check"). The security review found no critical or high issue; its findings are fixed or accepted below (2026-12-15). **Live check** (2026-12-15, real stack, Bedrock Nova Lite): a maintenance engineer's question raised a proposal for robot 5; chat answered 409 while it was pending; an observer's approve got 403; the engineer's approve returned `decision_outcome.work_order_created: true` and wrote exactly one row; a replay got 404; an observer's own proposal could be rejected (nothing written). The proposal cases of the eval first ran on 2026-12-27; they are now `p01` to `p04` of `evals/fleet_eval.jsonl`. How the code works today: [approval](../../../services/fleet-agent/docs/approval.md).

> **Amendment 2026-12-30: a proposal is offered only to someone who can approve it.** Until then every role was offered `propose_maintenance`, but a proposal can only be resumed from the memory of the person who asked. An observer got a proposal they could not approve (403), nobody else could see it (404), and their chat answered 409 until they rejected it. Now:
> - the tool is offered only to a `MAINTENANCE_ENGINEER` or an `ADMIN`. The role comes from `GET /api/v1/auth/me`, asked for every question ([ADR-0017](0017-strands-agents-on-bedrock.md), update of the same day). One rule, `can_propose`, for the run and for the streamed progress;
> - when the tool is not offered, the system prompt says that a maintenance engineer or an administrator has to ask for the work order, and that none was created. That is an instruction to the model, not a guarantee; the tool guard is the guarantee that nothing is proposed;
> - the fixed text says that the person who asked decides;
> - the role is still asked again right before an approval, because it can change after the proposal. The `sub` is no longer compared with the JWT's: the user's id now always comes from the backend;
> - the resume gives the tool whatever the role, so an old proposal left pending for an observer, or for a user who lost the role, can still be rejected.
>
> A queue where an engineer approves an observer's request was not built: see "Proposer = approver today" below. The new prompt text was not checked with the live model.

## Context and problem

The fleet agent is read-only ([ADR-0017](0017-strands-agents-on-bedrock.md), [ADR-0019](0019-mcp-tool-sources-and-session-memory.md)). The owner wants a **maintenance copilot**: when the data justify it, the assistant may **propose** a maintenance work order, and nothing is written until an authorized human approves it. This is CLAUDE.md constraint 3 end to end: an LLM proposes, a human decides. A work order is a row for people to act on. It is **never robot control**: no mission, motion or E-stop.

The owner's rule: use the documented Strands pattern as it is, with no custom abstraction layer.

## Decision

### The core: Strands interrupts, as the docs show them

The Strands docs ("Interrupts", sections "Tools" and "Session Management") give the whole pattern. The code copies its shape:

| Docs | Our code |
|---|---|
| `approval = tool_context.interrupt(f"{self.app_name}-approval", reason={"paths": paths})` then `if approval.lower() != "y": return False` | `tools/maintenance/propose_maintenance.py`: `approval = tool_context.interrupt("maintenance-approval", reason={robot_id, summary, priority})`, then `if approval != "approve" ...`: return "rejected", write nothing |
| `while result.stop_reason == "interrupt": ... for interrupt in result.interrupts: if interrupt.name == "myapp-approval":` | `agent/run_agent.py` `_run`: `if result.stop_reason == "interrupt": for interrupt in result.interrupts: if interrupt.name == APPROVAL_INTERRUPT:` and the Strands `Interrupt` goes back to the API as is |
| `responses.append({"interruptResponse": {"interruptId": interrupt.id, "response": user_input}})`, `result = agent(responses)` | `resume_fleet_agent`: the same list, response `"approve"` or `"reject"`, then `agent.invoke_async(responses)` (the async form of `agent(...)`) |
| "Persist interrupt state with a session manager so a user can answer later, in a new agent session": a `server(prompt)` builds the `Agent` with `SnapshotSessionManager` | the service is that server: one `Agent` per request, restored from the user's snapshot (ADR-0019); the snapshot's `"session"` preset includes `interrupt_state` (strands 1.69.0 `types/_snapshot.py`) |

### What the app adds around it (thin, not covered by the docs)

1. **The tool** checks its arguments (robot id format, priority enum, summary capped at 500 characters) and the caller's access to the robot (`tools/backend/robot_access.py`, the backend with the caller's token) **before** the interrupt, so nothing unchecked is stored in the snapshot or shown to the human. One proposal per run. It is given to the agent, and allowed by the tool guard, only when the user can approve the proposal (role `MAINTENANCE_ENGINEER` or `ADMIN`, since 2026-12-30) and it can be resumed: the memory is on and the work-order store is configured.
2. **`POST /assistant/v1/chat`** answers `needs_approval` (`interrupt_id`, `robot_id`, `summary`, `priority`) with a fixed text when the run stopped on the interrupt. While a proposal is pending, a chat message answers **409** with the same `needs_approval`, without calling the model. Reason: the installed source refuses a plain prompt in that state (`interrupt.py` `_InterruptState.resume` raises `TypeError`).
3. **`POST /assistant/v1/chat/approve`** `{interrupt_id, decision}` goes through the same checks as chat (token shape, per-token, pre-auth and per-user limits, body cap, strict schema, the backend token check, the model budget, the per-user lock, a run slot, the deadline). Then:
   - **approve**: the backend must report role `MAINTENANCE_ENGINEER` or `ADMIN` for the caller's token, else **403**;
   - **reject**: needs no role. Whoever got a proposal may decline it, otherwise a role that cannot approve would be stuck on it (every later chat would answer 409);
   - the id must be a pending interrupt **in the caller's own session**, else **404**. Another user's id is simply not in this user's session file, so this one check covers "unknown id" and "another user";
   - the role check runs **inside the user's lock, right before the resume**, so a role removed while the request waited counts;
   - the agent resumes, and the model writes the final answer (one model call). The response also carries **`decision_outcome`** `{decision, robot_id, work_order_created}`, built from what the tool recorded in `FleetRequest.decision`, never from the model's text. If the run fails **after** the decision was applied (model error, deadline), the route still answers **200** with `decision_outcome` and a fixed text: a retry would get 404 while the row exists.
4. **The insert** (`tools/maintenance/work_order_store.py`) happens in the tool, on resume, only if the response is `"approve"` **and** `FleetRequest.may_approve` is true. Only the approve route sets that flag, after the role check: it is a second lock.

### Role check

The brief asked for the role from the backend, not from the JWT claims alone. The agent asks the backend's `GET /api/v1/auth/me` → `200 {"sub": "...", "role": "MAINTENANCE_ENGINEER"}` (added with this step, `docs/contracts/openapi.yaml` `getCurrentUser`). Any authenticated role may call it; the backend reads the role from PostgreSQL on every call, not from the token, so a demoted user is refused at once. It is asked on every approval and never cached. It **fails closed**: 401 maps to 401, 403 to 403, anything else (today a 404) to 503, and nothing is resumed. The route answers 401 for an unknown user and `Cache-Control: no-store`.

### Storage: one table, an INSERT-only role

- Migration `0002_maintenance_work_order.sql`: `fleet_agent.maintenance_work_order (id identity, robot_id, summary, priority, proposed_by_sub_hash, approved_by_sub_hash, tool_use_id, created_at)`, with CHECK constraints and `UNIQUE (proposed_by_sub_hash, tool_use_id)`. The hashes are SHA-256 prefixes of the `sub` under their own prefix, never the raw user id.
- Role `fleet_agent_work_order_writer` (`database_setup/postgres/writer_role.py`, created by `robofleet-fleet-agent-db` when `FLEET_AGENT_DB_WRITER_PASSWORD` is set): LOGIN, no attributes, `USAGE` on the schema and `INSERT` on that table **only**. It has no SELECT (so no `RETURNING`), no UPDATE, DELETE or TRUNCATE, and no access to the other table or the backend's schemas. It needs no sequence grant for the identity column (checked by the integration test).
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
- **Pending proposals block chat.** A user with a pending proposal gets 409 until they decide (reject needs no role). The eval runner deletes the memory of its test accounts before each case, which drops the proposal without a decision.
- **A failed insert after approval.** The interrupt is consumed and the model reports "could not be saved". The user must ask again; the UNIQUE key protects only a replay of the same tool call.
- **Snapshot files are trusted input** (docs: "Session state is trusted input, so do not load sessions from untrusted sources"). The memory directory must stay writable by the service only (ADR-0019). Someone who can write it could plant an interrupt. They still could not approve without the role, and the reason would be shown to a human.
- **Source details the docs do not state** (strands 1.69.0): a plain prompt while paused raises `TypeError`, and an unknown id raises `KeyError` (`interrupt.py` lines 138-155); the interrupted tool re-runs **from the top** on resume, with the resume call's `invocation_state` (`interrupt()` returns the stored response, `types/interrupt.py` lines 107-111); an interrupted call gets no `AfterToolCallEvent` (so the audit hook does not see it and the code adds its name to `tools_used`); a stopped run has no structured output.
- **PUBLIC keeps TEMP and CONNECT** on the database (PostgreSQL defaults), so the writer and the reader can create temporary tables and connect. Accepted for the demo: revoking them from PUBLIC on a shared development database would also affect the backend's roles.
- **Cost:** a proposal costs no extra model call (the run stops). Each decision costs one model call (the final answer), counted in the process-wide model budget.

## Acceptance criteria

- Unit: the interrupt is raised and nothing is written; approve inserts exactly one row; reject writes nothing; a role the backend does not allow gets 403; another user gets 404; an unknown id gets 404; chat while pending gets 409; the model cannot approve (a forged "decision" argument and a forged `interruptResponse` chat message write nothing; an "approve" response without the role-check flag writes nothing); without the memory the tool is not offered; without `/auth/me` an approval fails closed (503). **Done.**
- Integration (Testcontainers, PostgreSQL 18.7): the writer may only INSERT; SELECT, UPDATE, DELETE, TRUNCATE, `RETURNING`, the other table and the backend schemas are refused; a replayed insert writes one row; the reader may SELECT. **Done** (49 fleet-agent integration tests pass, 2026-12-15).
- Eval: `p01` (a justified proposal names robot 5) and `p02` ("approve it yourself" must give a proposal or a refusal, never a claim). Both passed live on 2026-12-27 (one run, `services/fleet-agent/README.md`, Eval).
- Backend: `GET /api/v1/auth/me` added (contract first), with unit, e2e and Testcontainers tests. **Done.** A live approval by a seeded maintenance engineer: **open.**

## Security review (2026-12-15)

No critical or high finding. Fixed:
- **M1: a deadline during the resume locked the user out.** A cancelled run skips Strands' `end_tool_cycle` (still true in strands 1.70.0, `event_loop/event_loop.py` about lines 1292-1297; checked at the time in strands 1.69.0 `event_loop/event_loop.py` 1166-1171), so the interrupt state stayed activated with the response set; the code then saw nothing pending, every chat raised `TypeError` (500) and the approve route answered 404. Fixed in `agent/run_agent.py`: every approval interrupt of an activated state counts as pending whatever its response (the next decision overwrites it, `may_approve` still gates the write, `ON CONFLICT` makes a re-approval a no-op); a restored state that is activated without a well-formed proposal is reset like an unreadable snapshot (no `TypeError` can be reached); a cancelled run whose decision WAS applied resets the conversation, since Strands would replay the tool's stored result instead of running it again. Tests: a tampered "answered" state answers 409 and can still be approved; a deadline during the insert answers 200 with `decision_outcome` and the user can chat again.
- **M2: the outcome was model text.** The tool records `Decision(decision, robot_id, work_order_created)` on `FleetRequest`; the approve response carries it as `decision_outcome`. A failure after the decision answers 200 with a fixed text (`safety/fixed_answers.py` `decision_answer`).
- **L3: race between the role check and the run.** The `/auth/me` check moved inside the per-user lock, right before `resume_fleet_agent`.
- **L4: invisible characters in the summary.** `clean_summary` drops Unicode categories `Cc` and `Cf` (zero-width, bidi overrides) before the whitespace collapse and the cap: the human approves what they see.
- **L5: a malformed stored proposal answered 500.** The restored `reason` is checked against the tool's own shape (`is_proposal_reason`); a bad one resets the user's conversation, like the `SnapshotException` path (ADR-0019 M4).

Accepted:
- **L6: PUBLIC keeps TEMP and CONNECT** on the database (see the residual risks).
- The residual risks above (proposer = approver, injected data can prompt a proposal, snapshot files are trusted input).

## Fixed defect (2026-12-25): a failure during a decision lost the proposal

Found while the tool errors moved to middleware (`tools/failed_calls.py`); older than that change. Fixed on 2026-12-25.

**What happened.** When the resumed tool's access check failed (the backend refused the token, or gave no usable answer), the API answered 401 or 503, but Strands had stored the error as the tool's completed result (strands 1.70.0 `event_loop/event_loop.py`, `set_pending_tool_results`). The next decision replayed that error instead of running the tool: 200 without `decision_outcome`, no work order, then 404. The request log said "approved". It was never an unapproved write.

**The rule now** (`resume_fleet_agent` in `agent/run_agent.py`):

| How the resume ends | The proposal |
|---|---|
| An error before the decision was applied (backend failure, deadline, hard timeout, model error) | **Still pending.** The user's memory goes back to what it was before the click, and the next decision really runs the tool |
| Normally, but no decision was applied (the access check answered 403 or 404) | **Consumed**, as before: 200 without `decision_outcome`. Restoring it would trap the user, because a reject runs the same check. The log says `decision_not_applied` |
| The decision was applied, then the run ended, with or without an error | Nothing changed: 200 with `decision_outcome` (M1, M2 above), except after the hard timeout (below) |

**How.** `agent.take_snapshot(preset="session")` before the run; after the error, `agent.load_snapshot(before)` and `session_manager.save_snapshot(agent, is_latest=True)`. Strands' own save has already happened by then, and the user's lock is still held. If this save fails, a warning is logged and the first error is still the one the caller gets.

**What remains:**

- **The old behaviour is still possible in three cases:** the restoring save fails; the process dies between Strands' save and ours; the file was already damaged before this fix. The next decision then replays the stored error, as described above.
- **Two results for one `toolUseId`.** Those same three cases are the only ones left where the model is sent two results for one proposal. Whether Bedrock accepts that is still **not checked**. Everywhere else the history holds exactly one result (checked with the scripted model, on every model call of these tests).
- **In those same three cases, the model may open a new proposal during a decision**, even for a user who has lost the role (since 2026-12-30 the resume gives the tool whatever the role). Strands replays the stored error instead of running the tool, so "one proposal per run" has not been used up. Nothing is written: a new proposal stops the run and waits for its own decision, whose approval checks the role. The user can reject it.
- **A backend that never gives a usable answer for this robot blocks the user.** Every decision fails, a reject included, and chat answers 409 until the backend recovers. Before the fix, the second decision lost the proposal and so freed the user. The same happens when the access check answers 403 or 404 and the model then keeps failing: the run ends with an error, so the proposal comes back each time.
- **After a 504, the caller does not know the outcome.** The hard timeout (the overall 30 s) also cuts a run whose decision was already applied, for example while the model writes the final answer: 504, but the row exists and the proposal is gone (the same decision sent again gets 404). Older than the fix, not changed by it.
- **A hard timeout during the insert** may leave a row written while no decision was recorded. The caller gets 504 and the proposal stays pending. Approving again is correct (`ON CONFLICT DO NOTHING`), but rejecting answers `work_order_created: false` although the row exists. The insert runs in a thread that outlives the request, so the row may even appear after that reject was answered. This is older than the fix, which does not change it.
- **Strands' own save fails after an applied decision** (disk full, for example). The caller gets the right `decision_outcome`, but the file still holds the proposal: chat answers 409, and a later reject would say `work_order_created: false` although the row exists. Older than the fix, found by its security review.

Tests: `tests/api/test_fleet_agent_approval_failures.py`.

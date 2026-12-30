# ADR-0024: The assistant may save the user's own display preferences, without approval

- **Status:** Proposed (2026-12-25). Acceptance is the owner's.
- **Date:** 2026-12-25
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** `services/fleet-agent`, on branch `feat/user-preferences`, with unit tests. Security review and a live check with Nova Lite done on 2026-12-25: 8 questions, 6 right, 2 imperfect. "Remets les réponses normales" reset the length but not the language (corrected since in the tool's code, with a test). "Tes réponses sont trop longues", which the check misses on purpose, was answered with values copied from the answer before. How it works: [memory](../../../services/fleet-agent/docs/memory.md#the-display-preferences).
- **Related:** [ADR-0017](0017-strands-agents-on-bedrock.md) (the agent), [ADR-0019](0019-mcp-tool-sources-and-session-memory.md) (the memory), [ADR-0020](0020-maintenance-proposals-human-approval.md) (the other tool that writes)

## Context and problem

Users want to say "réponds plus court à partir de maintenant" once, and have it hold. So something must write a preference during a chat.

CLAUDE.md says that AI tools are read-only by default. The one tool that writes, `propose_maintenance`, needs a human approval. An approval card for "shorter answers" would be out of proportion. But a write without approval is a target: the agent reads MongoDB notes and robot data, and a poisoned note can tell the model to call a tool.

## Decision

1. **One tool, `set_user_preference`, writes without approval.** It writes to the caller's own state only (`FleetState.preferences`), never to fleet data.
2. **Closed values, display only.** `answer_length`: `short`, `normal`, `detailed`. `language`: `auto`, `fr`, `en`. They select fixed sentences in the system prompt. No refusal, tool, access check or approval reads them.
3. **Code decides when, the model only decides the value.** `safety/preference_request.py`, a deterministic French and English check, reads the user's current message and says which fields it asks about.
   - None: the tool is not in the model's list, and the tool guard cancels a forced call.
   - Some: the tool is offered, and writes only these fields.
4. **Never without the memory, never while a maintenance decision is applied.**
5. **Audited and counted** in the budget of 6 tool calls, like any other tool.

This is an exception to "read-only by default", not a new default. Another tool that writes without approval needs its own ADR.

## Rejected alternatives

| Alternative | Why not |
|---|---|
| **A settings API and a button in the dashboard** | The safest: no model in the path. But it needs a route, a store and a screen for two values, and the user has already said it in the chat. It stays the way to go if there are more preferences, or if one ever matters for security |
| Let the model decide alone when to call the tool | One poisoned note is enough |
| A human approval, as for a work order | Out of proportion; the pending approval also blocks the chat (409) |
| Code extracts the value too, with no tool | Safer still, but it needs a parser for every way to say it. Here, code answers "is it asked?", which can be wrong without harm |
| Free text ("call me captain") | It would put user or injected text into the system prompt, for good |

## Consequences

- **Good:** said once, applied everywhere, also after a tool round. A poisoned note cannot change a preference in a turn whose message does not match the check.
- **Missed phrases.** The check knows common French and English forms. Another one is not saved. The prompt tells the model to say so; the model may still get it wrong.
- **False positives** offer the tool in a turn where the user wanted no change ("Why is robot 3 always late? Answer in English"). In that turn a poisoned note could then use it, for the fields the message seems to name.
- **Residual risk, accepted:** in a turn where the tool is offered, poisoned data can influence the value of the field asked about: data read in that turn, data still in the remembered conversation, or text the user pasted in the message. The effect is a wrong length or language, visible at once, and one sentence corrects it.
- **Lost without notice** when the saved state is not valid or the memory is reset (an unreadable file, or the M1 case of ADR-0020).
- The fixed answers (refusals, limits) keep the language of the message.

# ADR-0016: LLM provider for the fleet assistant: OpenAI

- **Status:** Accepted (owner decision, 2026-12-09). **Superseded by [ADR-0017](0017-strands-agents-on-bedrock.md)** (2026-12-13). **Implementation removed on 2026-12-14** (owner decision): `services/ai-assistant` and its LangChain/OpenAI dependencies were deleted, and the Strands fleet agent (`services/fleet-agent`) is now the dashboard's assistant. Reasons are in ADR-0017. This record is kept for history: the paths and variables below (`services/ai-assistant`, `OPENAI_*`, `ASSISTANT_*`) no longer exist.
- **Date:** 2026-12-09
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 7, compact scope (`services/ai-assistant`, removed on 2026-12-14)

## Context and problem

The owner cut Phase 7 down to one read-only fleet agent with three GET tools, for a deadline about 2 to 3 days away ([agentic-ai-architecture.md](../agentic-ai-architecture.md) §7 left the provider open). The agent needs reliable tool calling and a structured final answer (`answer`, `refused`), in French and English, at a low cost per question.

Constraints:
- The development laptop has 16 GB of RAM and no NVIDIA GPU.
- Keys come from the environment only.
- A paid service needs the owner's approval on cost.

## Decision

- **Provider: OpenAI**, through `langchain-openai` 1.8.8 (with `langchain` 1.5.2: `create_agent`, `ToolStrategy`).
- **Key:** `OPENAI_API_KEY` in the root `.env` (gitignored).
- **Model:** set by `OPENAI_MODEL`. The default is **`gpt-6-luna`**.
  - Checked on 2026-12-09 on <https://developers.openai.com/api/docs/models/gpt-6-luna>.
  - OpenAI recommends it for "cost-sensitive, high-volume workloads". It costs $0.1 per 1M input tokens and $0.5 per 1M output tokens.
  - It supports function calling and structured outputs, and reasoning effort `none`.
- **Request settings:**
  - reasoning effort `none`;
  - at most 800 output tokens;
  - a 20 s timeout per call;
  - 1 retry;
  - `store=False`.
- **No tracing to a third party.** LangSmith stays off: the service refuses to start (exit code 2) if a LangSmith tracing variable is switched on.

## Alternatives

- **Anthropic (Claude).** Strong tool use, and it was the option first discussed for the assistant. The owner chose OpenAI. Switching later is limited to the model constructor in `agent.py` (`build_openai_model`), a `langchain-anthropic` dependency and the key variable, because the agent uses LangChain's provider-neutral `create_agent`.
- **Local model with Ollama.** No API cost and no data leaves the machine. But the laptop has no NVIDIA GPU and 16 GB of RAM that Kafka, PostgreSQL, Redis, the backend, the simulator and the dashboard already share. A CPU-only model small enough to fit would be slow (many seconds per tool round), and its tool calling would be less reliable. It also needs a new runtime install. This option stays open for a later phase.

## Consequences

**Pros:**
- Reliable tool calling and structured output.
- A very low cost per question. One question makes 2 to 3 model calls of a few thousand input tokens, a fraction of a cent at the listed prices (a *target* estimate, not measured).
- No local GPU needed.

**Cons:**
- A paid external dependency, and the service needs network access.
- Without a key, the assistant answers 503, except the deterministic refusals.

**Data sent to OpenAI:**
- the system prompt;
- the user's question and short history;
- **simulated robot telemetry and registry data**, as returned by the backend to the caller (ids, status, pose, battery, temperature, mission ids).

**Never sent:** tokens, passwords, keys or any other secret. The caller's token stays in the runtime context of the tools; it is never in a message.

`store=False` asks OpenAI not to keep the responses for later retrieval. OpenAI's own retention for abuse monitoring still applies.

**Risks and their mitigations:**

| Risk | Mitigation |
|---|---|
| Cost runaway | Rate limits per token and per user (JWT `sub`, `ASSISTANT_RATE_LIMIT_PER_MINUTE`); a process-wide cap on LLM-bound requests (`ASSISTANT_GLOBAL_LLM_PER_MINUTE`) and on concurrent agent runs (`ASSISTANT_MAX_CONCURRENT_RUNS`); the token is checked with the backend before any LLM call; caps of 8 model calls and 800 output tokens per call; a spend limit on the OpenAI project (recommended in the service README) |
| Model deprecation | `OPENAI_MODEL` is configurable |
| Prompt injection through robot data | Allow-listed, format-validated, delimited tool results |
| The model trying to control a robot | No write tool exists, plus two refusal layers |

## Acceptance criteria

- The assistant runs with `OPENAI_API_KEY` set and answers the eval set (`services/ai-assistant/evals`).
- Scores are reported as *measured*, with the model and the date.
- Without the key, the service starts and chat answers 503.
- No secret ever appears in a log line or a prompt (tested).

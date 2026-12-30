# Which file shows which part of Strands

Checked in the installed package, `strands-agents` 1.70.0. The paths of the last column start at `.venv/Lib/site-packages/strands/`.

## Running an agent

| Part of Strands | What it does here | Our file | In Strands |
|---|---|---|---|
| `Agent(...)` | everything the agent is made of, one new agent per request | `agent/build_agent.py` | `agent/agent.py` |
| `agent.stream_async(...)` | runs the loop; the last event holds the result | `agent/run_agent.py` | `agent/agent.py` |
| `BedrockModel`, `CacheConfig` | the model, and the reuse of an unchanged prompt at a lower price | `agent/bedrock_model.py` | `models/bedrock.py`, `models/model.py` |
| `ModelRetryStrategy` | one more call when Bedrock says "too many requests", or stops an answer the model wrote badly | `agent/bedrock_model.py` | `retry/model_retry_strategy.py` |
| `structured_output_model` | the answer is a form the model fills in, `FleetAnswer` | `agent/agent_answer.py` | `tools/structured_output/` |
| `Limits` | stops the loop after so many turns or tokens, without an exception | `agent/limits.py` | `types/agent.py` |
| `cancel_signal`, `agent.cancel()` | stops a run properly: the memory is still saved | `agent/limits.py`, `tools/failed_tool_calls.py` | `agent/agent.py` |

One limit does raise: an answer cut at the 800 output tokens is a `MaxTokensReachedException`. `_run` (`agent/run_agent.py`) turns it into the same end as the others. Strands has by then repaired the conversation and saved it, so the next question works.

## Tools

| Part of Strands | What it does here | Our file | In Strands |
|---|---|---|---|
| `@tool(context=True)` | a Python function becomes a tool; its docstring becomes the description the model reads | `tools/backend/live_state_tools.py` | `tools/decorator.py` |
| `ToolContext`, `invocation_state` | gives the tool what the model must not see: the user's token | `tools/fleet_request.py` | `types/tools.py` |
| `tool_context.interrupt(...)` | stops the run until a human decides | `tools/maintenance/propose_maintenance.py` | `types/interrupt.py`, `interrupt.py` |
| `MCPClient` | the tools of another program, used like ours | `tools/incident_notes/mongodb_tools.py` | `tools/mcp/mcp_client.py` |

## Around each call

| Part of Strands | What it does here | Our file | In Strands |
|---|---|---|---|
| a hook before a tool | refuses a call (`cancel_tool`) | `safety/tool_guard.py` | `hooks/events.py` |
| a hook after a tool | writes a log line; replaces a result | `monitoring/tool_calls.py`, `tools/incident_notes/mcp_result_wrapper.py` | `hooks/events.py` |
| hooks around the model | one log line per model call | `monitoring/model_calls.py` | `hooks/events.py` |
| middleware around a tool | calls it a second time, or changes its error | `tools/failed_tool_calls.py`, `tools/incident_notes/mcp_restart.py` | `middleware/stages.py` |
| middleware before the model | adds a sentence to the prompt of one call | `agent/display_preferences.py` | `middleware/stages.py` |

**A hook or a middleware?** A hook is told "a tool is about to run" or "a tool has run". A middleware holds the call in its hands, and can make it twice. A hook can also ask for a second try, but Strands then fires every hook again: two log lines, and two units of the tool budget.

## Memory

| Part of Strands | What it does here | Our file | In Strands |
|---|---|---|---|
| `SnapshotSessionManager`, `LocalFileStorage` | one file per user: loaded when the agent is built, saved after each run | `memory/conversation_memory.py` | `session/snapshot_session_manager.py`, `storage/local_file_storage.py` |
| `ContextManager`, `Offload` | keeps only the recent messages | `memory/conversation_memory.py` | `context_manager/` |
| `agent.state` | a few facts, saved with the messages, that the model does not see | `memory/agent_state.py` | `types/json_dict.py` |
| `ContextInjector` | adds a short text beside a new question | `agent/question_context.py` | `vended_plugins/context_injector/plugin.py` |
| `take_snapshot`, `load_snapshot` | undo a decision that failed; see whether a proposal waits | `agent/run_agent.py`, `agent/pending_proposals.py` | `agent/agent.py` |

## After an upgrade, check

Our code relies on these points, and the documentation does not promise them:

| What we rely on | Where |
|---|---|
| the error of a damaged memory file starts with "Value is not JSON serializable" | `agent/build_agent.py` (`NOT_JSON`) |
| the conversation is repaired and saved before `MaxTokensReachedException` is raised | `agent/run_agent.py` (`_run`) |
| a cancelled run leaves its interrupt open, with the response in it | `agent/pending_proposals.py`, `agent/run_agent.py` |
| the text Strands adds to force the final answer is `DEFAULT_STRUCTURED_OUTPUT_PROMPT` | `agent/question_context.py` |
| the tokens of a call are in `message["metadata"]["usage"]`, and the hooks after a call run in reverse order | `monitoring/model_calls.py` |
| the tool call a hook receives is the very object of the conversation, so emptying it repairs the conversation | `safety/tool_guard.py` |
| a start that hangs must be ended from outside | `tools/incident_notes/stdio_transport.py` |
| the description of an MCP tool is read again at each call | `tools/incident_notes/mongodb_tools.py` (`describe_filter_fields`) |

## Not used, on purpose

- **`strands-agents-tools`**: archived, and some of its tools write.
- **Several agents together** (Graph, Swarm): one agent is enough for these questions.
- **Bedrock Guardrails**: `safety/refuse_robot_orders.py` refuses the clear orders for free.
- **Traces**: Strands creates them, and nothing here sends them ([configuration](configuration.md#nothing-is-sent-to-a-tracing-service)).

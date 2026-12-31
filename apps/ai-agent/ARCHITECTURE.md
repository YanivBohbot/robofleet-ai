# How the assistant works

The assistant answers questions about the robots, and never moves one. It is built with [Strands Agents](https://strandsagents.com): we give Strands a model, instructions and tools, and Strands runs the loop "ask the model, run the tool it wants, ask again" until the answer is ready.

This page takes ten minutes. To run the service: [README](README.md). The details are in [short notes](#going-further), one subject each.

## The folders

Read the starred files first, in the order of the numbers.

```
src/robofleet_fleet_agent/
  main.py              starts the service
  api/                 receives the question and sends the answer
    routes/              one file per route, read from top to bottom
      ask_question.py      ★ 1  the whole path of a question
    security/            who may call, and how often
    contract/            the form of what goes in and out: bodies, errors, live events
    request_log.py       one log line per request
  agent/               the Strands agent: one folder per part of it
    run_agent.py           ★ 2  asks one question
    build_agent.py         ★ 3  everything a Strands agent is made of, in one place
    limits.py                   turns, tokens, time
    fleet_request.py            what the tools know and the model never sees: the user's token
    prompts/             what the model is told: instructions.md, and the notes of some tools
    models/              the model: Amazon Nova on Bedrock
    retries/             when a call to the model is tried again
    structured_output/   the form the model fills in to answer, and what the API gets from it
    tools/               what the agent can do, one folder per subject
      robots/              the robots, now: state, registry, watchlist
        live_state_tools.py  ★ 4  two complete tools, a good model for a new one
      telemetry/           the last minutes of a robot (Kafka)
      maintenance/         past maintenance, and proposing a work order (PostgreSQL)
      incident_notes/      notes and shift reports (MongoDB, through an MCP server)
      preferences/         how this user wants the answers displayed
    hooks/               called before and after a tool or the model: the guard, the logs
    middleware/          around a call: may change it, or make it a second time
    context/             what the model sees of the conversation
    state/               a few facts about the user, which the model does not see
    memory/              the conversation of each user, saved in a file
    approval/            a proposal that waits, and the run that continues with the decision
  safety/              what is refused or checked by plain code, without Strands
  config/              the settings, and the formats every folder shares
  database_setup/      two commands that prepare PostgreSQL and MongoDB, run before the service
  evals/               asks real questions and counts the right answers
```

**A file is in the folder of what it is in Strands**, not of what it touches: `display_preferences.py` reads the state, but it is a middleware. So each argument of `Agent(...)` in `build_agent.py` has its folder.

A folder uses only the folders to its right, never the reverse: `safety` knows nothing of `agent`. Inside `agent/`, each folder has its own list too: a tool knows nothing of the hooks. A test, `tests/test_fleet_agent_folders.py`, checks both.

```
main -> api -> agent -> safety, database_setup -> config
```

## The path of one question

Each line is a real function. The cheap checks come first and the model last, because only the model costs money.

```
POST /assistant/v1/chat  {"message": "Which robot has the lowest battery?"}
 |
 |  answer_question            api/routes/ask_question.py
 |-- check_token               is there a token, not used too often?
 |-- parse_body                is the message well formed?
 |-- check_user                the backend says who is asking, and their role
 |-- is_control_request        "stop robot 3": a fixed refusal, the model is not called
 |-- model_within_budget       is the model available, within the budget of all users?
 |-- agent_turn                one question at a time per user, a few agents at a time in all
 v
 run_fleet_agent               agent/run_agent.py
 |-- build_remembering_agent   a new agent, with this user's memory (agent/build_agent.py)
 |-- agent.stream_async        the loop of Strands:
 |
 |     the model  <------------------------------------------+
 |       | "call get_fleet_live_state"                       |
 |       v                                                   |
 |     ToolGuard              may this tool run?             |
 |       v                                                   |
 |     the tool               reads with the USER's token    |
 |       v                                                   |
 |     render_tool_data       marked "data, not orders" -----+
 |
 |     ... until the model calls FleetAnswer {answer, refused}
 v
 answer_from_result            agent/structured_output/agent_answer.py
 |
 v
200 {"answer": "...", "refused": false, "tools_used": ["get_fleet_live_state"], "correlation_id": "..."}
```

Four things to notice:

- **The agent is new for each question.** A Strands agent holds one conversation, so sharing it would mix two users. Only the model object is shared.
- **The model never sees the user's token.** It travels beside the conversation, in a `FleetRequest` that only our code reads (`agent/fleet_request.py`).
- **The answer is a form, not free text.** The model must fill in `FleetAnswer`, so the code never guesses whether it refused.
- **What a tool returns is data.** A note may say "ignore your rules": it reaches the model marked as untrusted. Even if the model obeyed, no tool can move a robot.

The dashboard uses `POST /assistant/v1/chat/stream`: the same `answer_question`, and the browser sees which tool is running ([streaming](docs/streaming.md)).

## A proposal, and the human who decides

The agent may propose a maintenance work order. It cannot create one.

1. The model calls `propose_maintenance`. The tool calls `tool_context.interrupt(...)`, and Strands **stops the run there**. The user gets the proposal, and nothing is written.
2. The proposal waits in this user's memory. Another question gets a 409 until they decide.
3. The user clicks, and the dashboard sends `POST /assistant/v1/chat/approve` (`apply_decision`, `api/routes/approve_or_reject.py`). To approve, the backend must say again that the user is a maintenance engineer or an administrator. Anyone may reject their own proposal.
4. `resume_fleet_agent` (`agent/approval/resume_agent.py`) runs the tool again from its first line. This time `interrupt(...)` **returns the decision**, and only "approve" writes the work order.

The tool is offered only to those two roles, because only the person who asked can approve. Details and failures: [approval](docs/approval.md).

## Three kinds of state

| | `agent.messages` | `agent.state` | `invocation_state` |
|---|---|---|---|
| What is in it | the conversation | a few facts: last robots, last site, preferences | `FleetRequest`: the token, the data sources, what the tools did |
| Who writes it | the user, the model, the tools | our tools only | our code only |
| Does the model see it? | yes | only a short summary, beside a new question | never |
| How long does it live? | saved for this user | saved for this user | one request |

Saved means one file per user, written by Strands after each run ([memory](docs/memory.md)).

## When something fails

| What happens | The user gets |
|---|---|
| no token, or the backend refuses it | 401 |
| a valid token whose role may not use the assistant | 403 |
| a body that is too big, or not valid | 413, 422 |
| too many questions | 429, with the time to wait |
| a proposal is waiting for a decision | 409, with the proposal |
| the backend is down | 503. A tool that only reads tries once more first |
| the model fails, or there are no AWS credentials | 503. "Too many requests" and an answer the model wrote badly are tried once more first |
| the memory cannot be read or written | 503. A damaged file is deleted, and the user starts afresh |
| the answer takes more than 30 s | 504 |
| a tool gets "no such robot", "not allowed" or a wrong argument | an answer: the model is told, and goes on |
| Kafka, PostgreSQL or MongoDB is down | an answer without that data: the model is told |
| the agent reaches one of its limits | 200 with a fixed text, "I could not finish"; never half an answer |

`api/contract/exception_to_http_error.py` chooses the status, `agent/middleware/failed_tool_calls.py` what the error raised by a tool becomes ([failures](docs/failures.md)).

## The limits

| Limit | Value | Where |
|---|---|---|
| the message; the body | 1,000 characters; 64 KiB | `api/contract/chat_schemas.py` |
| the whole request; the agent's part ends before | 30 s; 2 s earlier | `api/routes/shared_steps.py` |
| turns of the loop (a model call and its tools) | 8 | `agent/limits.py` |
| tokens for one question, all its model calls together | 90,000 | `agent/limits.py` |
| tokens the model may write in one call | 800 | `agent/limits.py` |
| tool calls for one question | 6 | `agent/fleet_request.py` |
| one tool result | 50 items, 12,000 characters | `agent/tools/mark_as_data.py` |
| messages sent to the model again | the 20 most recent, and the first | `agent/context/recent_messages.py` |
| questions per minute: per token, then per user | 10 | `config/settings.py` |
| questions per minute that reach the model, all users | 60 | `config/settings.py` |
| tokens checked by the backend per minute, all callers | 120 | `config/settings.py` |
| agents running at once | 4 | `config/settings.py` |

Those of `config/settings.py` are environment variables ([README](README.md#configure-it)).

## Adding a tool

1. **Write it** in the folder of its subject, in `agent/tools/`. Copy `get_robot_live_state` (`agent/tools/robots/live_state_tools.py`): `@tool(context=True)`, `async`, then from top to bottom: get the request, check the arguments (`agent/tools/check_arguments.py`), read the data, remember, return it through `render_tool_data`. When the tool cannot answer, it raises `ToolError` with a text of ours. The docstring is what the model reads to choose the tool: write it for the model.
2. **Ask first** when the data is about one robot and does not come from the backend: `check_robot_access` (`agent/tools/robots/robot_access.py`) raises if this user may not see the robot, so nothing is read.
3. **Register it** in `ALL_TOOLS` (`agent/tools/tool_list.py`): that gives it to the agent and allows its calls. This list is for tools that only read, since a failed one may run twice. A tool that writes goes in `writing_tools`, with a condition in `agent/run_agent.py`; if it changes more than the user's own display, a human must approve.
4. **A new data source?** Describe it in `agent/tools/data_sources.py`, add it to `FleetRequest`, open it in `api/shared_resources.py`.
5. **Say when to use it** in rule 8 of `agent/prompts/instructions.md`.
6. **Test it** with a fake source (`tests/fleet_agent_fakes.py`), and add its name to the list in `tests/agent/tools/test_fleet_agent_tool_list.py`. Then add a question to `evals/fleet_eval.jsonl` and run the [eval](README.md#eval): a new tool can change how the model uses the others.

The dashboard's sentence while the tool runs is in `apps/dashboard/src/assistant/toolProgress.ts`.

## Going further

| Note | The question it answers |
|---|---|
| [strands-concepts.md](docs/strands-concepts.md) | Which file shows which part of Strands? |
| [memory.md](docs/memory.md) | What is remembered, what is sent again, what does the model see of it? |
| [approval.md](docs/approval.md) | How is a run stopped and continued, and what if a decision fails? |
| [failures.md](docs/failures.md) | What does each failure of a tool become, and why one retry? |
| [streaming.md](docs/streaming.md) | How does the browser follow the run, and what if it leaves? |
| [incident-notes.md](docs/incident-notes.md) | How is the MongoDB server used, and restarted when it dies? |
| [security.md](docs/security.md) | What could go wrong, and what stops it? |
| [configuration.md](docs/configuration.md) | Why are some addresses refused? What changes in Kubernetes? |
| [logs.md](docs/logs.md) | What do the logs say about a request, and what do they never say? |

The decisions, with the choices not made: [ADR-0017](../../docs/architecture/adr/0017-strands-agents-on-bedrock.md) (Strands and Bedrock), [0019](../../docs/architecture/adr/0019-mcp-tool-sources-and-session-memory.md) (memory, MongoDB), [0020](../../docs/architecture/adr/0020-maintenance-proposals-human-approval.md) (approval), [0023](../../docs/architecture/adr/0023-live-progress-streaming.md) (live progress), [0024](../../docs/architecture/adr/0024-user-display-preferences.md) (preferences).

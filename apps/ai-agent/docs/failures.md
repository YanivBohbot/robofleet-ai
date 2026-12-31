# When a tool fails

A tool that cannot answer raises an error, and never decides what it becomes. One middleware, `agent/middleware/failed_tool_calls.py`, decides for all our tools.

| What the tool raised | The model is told | The run |
|---|---|---|
| `ToolError` | its message, for example "robot not found" | goes on |
| 403 from the backend | "forbidden" | goes on |
| 400 from the backend | "the backend rejected the parameters" | goes on |
| 401 from the backend | nothing more: no further model call | stops: 401 |
| the backend does not answer: network, timeout, 5xx | the result of a second try | stops if the second try fails: 503 |
| any other bad answer of the backend | nothing more | stops: 503 |
| wrong arguments | "invalid arguments" | goes on |
| any other exception | "the tool failed: answer without this data" | goes on |

The other lines give a fixed text because the text of an exception may hold an address or a password.

A tool raises `ToolError` (`agent/tools/check_arguments.py`) when it knows why it cannot answer: an unknown robot, a badly written id, Kafka or PostgreSQL down. The model can say so and use its other tools. The message is always our own text, with at most an id already checked: never what the model sent, never a text of the backend. The log counts the call as an error, without a class, since nothing crashed.

## Why one second try, and only for some tools

- **Only a failure that may pass**: `BackendTransientError`. A strange answer would be as strange the second time.
- **Only the tools that read** (`ALL_TOOLS`). `propose_maintenance` notes "one proposal made" before it asks the backend, so a second try would refuse itself.
- **Not when the run is cancelled**, before or during the pause of 0.2 s.
- **The whole tool runs again**, and each call to the backend may take 3 s. The 30 s of the request still hold.

## Traps in this file

- **Never put `try/except` around `next_fn`.** Strands stops a run for an approval with an exception: it would be swallowed.
- **`FleetAnswer` passes untouched**: the model needs the exact validation error to correct its answer.
- **A 401 is never replaced by an outage.** The tools of one turn run together, and the user must learn that their token was refused.

The MongoDB tools fail in another way: [incident notes](incident-notes.md#when-the-server-dies).

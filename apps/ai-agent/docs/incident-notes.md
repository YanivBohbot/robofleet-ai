# The incident notes (MongoDB, through MCP)

MCP is a standard way for a program to offer tools to an agent. The notes and shift reports are read through the [official MongoDB MCP server](https://github.com/mongodb-js/mongodb-mcp-server): a Node.js program that our service starts as a child process and talks to over its input and output. The data are fictional.

It is optional. Without `FLEET_AGENT_MONGO_MCP_URL`, without Node.js, or if the server does not start, the agent works with its other tools.

## Three tools out of many

| The model sees | What for |
|---|---|
| `mongo_find` | read the notes that match a condition |
| `mongo_count` | "how many", at the lowest price |
| `mongo_collection-schema` | the types of the fields |

Each description is sent with every model call, about 8,800 characters for the three, even for a question about a battery. That is why the others stay off.

**The server does not say which fields can be searched.** Nova Lite then sent an empty condition, read every note, and gave one robot's incident to another. `describe_filter_fields` (`agent/tools/incident_notes/mongodb_tools.py`) adds the fields to the tools' descriptions, and `MCP_PROMPT_NOTE` (`agent/prompts/tool_notes.py`) says how to use them. A test keeps both in step with `database_setup/mongodb/collections.py`. The measurements: [ADR-0019](../../../docs/architecture/adr/0019-mcp-tool-sources-and-session-memory.md).

## Why it can only read

Each protection stands alone, the strongest first:

1. The MongoDB user has the role `read` on one database.
2. The server runs read-only, with every other tool disabled, no JavaScript, 3 s and 20 documents per search.
3. `tool_filters` accepts three names only.
4. The child process receives its own settings, never our AWS keys or our other addresses.
5. A hook marks each result as untrusted data (`agent/hooks/mcp_result_wrapper.py`).

One difference from our own tools: nobody asks the backend whether this user may see the robot. Every role may read every robot today, and the notes are fictional (accepted in ADR-0019).

## When the server dies

Strands does not restart a server of this kind. `agent/middleware/mcp_restart.py` looks at a failed call and asks `McpServer.recover()` (`agent/tools/incident_notes/mcp_server.py`):

| The server | What happens |
|---|---|
| answered with an error (a wrong search) | the model gets the error |
| still answers "list your tools" | the model gets the error |
| no longer answers | it is restarted, about 2 s, and the call is made once more |
| was restarted less than 30 s ago, or does not come back | the model is told that this source is unavailable |

- **One restart for everybody.** The calls that failed together wait for the same task. A request that gives up does not stop it.
- **`restarts` is a counter**, read before each call. If it has changed when the call fails, somebody has already repaired the server, and the call only has to run again.
- **A call waits 10 s at most** for a restart, so that it does not keep the place of another user's question.
- **Why `StdioTransport.abort()` exists**: with Strands 1.70.0, a server that starts and stays silent blocks `start()` for ever, whatever its timeout, and `stop()` with it. `abort()` ends the process from outside.
- **The client has two threads of its own.** In the shared ones, a check could wait behind long Bedrock calls and condemn a healthy server.

Not covered: a server that is alive but never answers a call holds the question until its deadline.

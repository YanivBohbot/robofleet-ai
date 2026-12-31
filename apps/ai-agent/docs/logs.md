# The logs

One JSON object per line. Each line carries a `correlation_id`, which is also sent to the backend and returned to the user: one id finds everything about one question.

| Line (`msg`) | When | What it says | Written by |
|---|---|---|---|
| `chat request`, `chat stream request`, `approval request` | once per request, at its end | status, `outcome`, tools used, tokens, duration, how far it went (`stage`) | `api/request_log.py` |
| `tool call` | after each tool | the tool, `ok`, `error` or `cancelled`, the duration | `agent/hooks/tool_call_log.py` |
| `model call` | after each call to the model, failed ones too | duration, tokens, why it stopped | `agent/hooks/model_call_log.py` |
| `tool retried` | before a second try | the tool, the class of the error | `agent/middleware/failed_tool_calls.py` |
| `mcp server restart` | the MongoDB server was restarted | `ok` or `failed`, the duration | `agent/tools/incident_notes/mcp_server.py` |

**Never written:** the question, the answer, what a tool received or returned, the token, a password, the text of an exception. The lines of the libraries lose their arguments for the same reason (`config/json_logs.py`).

To know when reading them:

- `tools_used` holds the tools that **gave data**. A failed call has its own `tool call` line and is not in that list. The dashboard shows the list as "Data used".
- `refusal_replaced: true`: the model refused, but wrote that it would act all the same. The user got the fixed refusal.
- After a 503 or a 504, the request line has no tokens. The `model call` lines are the only trace of what was spent.
- A call cut by the 30 s limit of the whole request has no `model call` line.
- `duration_ms` of a model call does not count the pause before Strands calls again.
- `caller` is the start of the hash of the token: enough to see that two lines come from one client, not to know who.

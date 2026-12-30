# Live progress

`POST /assistant/v1/chat/stream` answers the same question as `/chat`, by calling the same `answer_question`. The only difference: the browser sees which tool is running. What travels, event by event: [README](../README.md#live-progress-streaming).

## One task, one queue

```
 stream_question                          a background task: answer_question
 api/routes/streamed_question.py          (token, limits, memory, agent: as on /chat)
   starts the task, waits for   <- queue --  a Response: refused before the agent started
   the first item (LiveRun,     <- queue --  OPENED: the agent has started
   api/routes/live_run.py)      <- queue --  a tool started, succeeded or failed
                                <- queue --  the final Response, always the last item
```

**The first item decides.** If it is a `Response` (401, 409, 429...), it is sent as it is, with its real HTTP status. Only when the agent has started does the route answer 200 and open the stream. After that, an error can only be in the `final` event.

## What the browser may see

Some Strands events hold the model's text, a tool's input, or the request with the user's token. So nothing is forwarded: `ToolProgress` (`api/contract/stream_events.py`) reads two fields and builds a new event `{id, name, status}`.

- Only the tools this run was given are named. `FleetAnswer`, or a name the model invented, is never shown.
- The `id` is our own counter.
- The text of the answer is not sent piece by piece: it is the input of `FleetAnswer`, and an unfinished one could show what a limit would have stopped.

## If the browser leaves

The route sets a signal, `live.cancel`, and waits. Strands stops at its next step, saves the memory, and the task frees the user's turn and the agent's slot. The task is never cancelled with `task.cancel()`: that could cut the saving. The same signal stops the running streams when the service stops (`drain_streams`, 5 s at most).

Two traps:

- **`on_event` never raises.** An error there would stop the run of the agent.
- **There are two ways to learn that the browser left**, depending on the version of ASGI the server announces: a message (2.3, uvicorn today) or a failed write (2.4). `LiveStreamResponse` handles both, and both are tested.

FastAPI has its own support for these events. It answers 200 before the first item, so a 401 or a 409 could no longer be a real HTTP status; and it cancels the task by force when the browser leaves. The decision: [ADR-0023](../../../docs/architecture/adr/0023-live-progress-streaming.md).

"""HTTP layer of the fleet agent: the app, the order of the checks, who may call, the wire format.

Role in the architecture: the entry point of the service. `main.py` serves `app.create_app()`
with uvicorn; every request goes through `pipeline/` before the agent
(`agents/fleet_assistant.py`) runs. This docstring is the MAP of the folder; each file's own
docstring says what it does, where it sits in the flow, and lists its functions.

Folder tree:

    api/
      app.py              the FastAPI app: lifespan wiring, the 4 routes, one log line a request
      pipeline/           the ORDER of the steps of one request
        steps.py          `Call`, `ChatPipeline`: steps 1 to 3 (both routes) and f to i
        chat.py           POST /assistant/v1/chat: the chat route's own steps (3a to 3e)
        chat_stream.py    POST /assistant/v1/chat/stream: the same steps, then SSE events
        approval.py       POST /assistant/v1/chat/approve: a human's decision (ADR-0020)
      security/           WHO may call, and HOW OFTEN
        bearer_token.py   the Bearer token's shape (step 1) and the correlation id
        access_check.py   the backend's verdict on the token, the per-user limit, approver role
        token_cache.py    hashes of the tokens the backend accepted recently
        rate_limits.py    the sliding-window limiters and their keys (token, JWT `sub`)
      contract/           WHAT goes over the wire
        schemas.py        the Pydantic request and response bodies (the dashboard's contract)
        request_body.py   the size-capped read and validation of a POST body
        responses.py      the log record (`Outcome`) and the 200 bodies
        problems.py       RFC 9457 problem details: `Problem` and `problem_response`
        error_mapping.py  backend, memory and model exceptions mapped to their HTTP problem
        stream_events.py  the allow-listed SSE events of the streaming route

Request flow (each step runs only if the previous one passed), and the file that owns it:

    `app.py` `_serve`: correlation id, then the route's pipeline method
    1.   the Bearer token has a valid shape, else 401 ......... security/bearer_token.py
    2.   the per-token rate limit, else 429 ................... pipeline/steps.py
    3.   all of what follows within 30 s, else 504 ............ pipeline/steps.py
    3a.  body: at most 64 KiB, valid JSON and fields, else 413/422  contract/request_body.py
    3b.  a token accepted < TTL ago skips 3b' and 3c .......... security/token_cache.py
    3b'. the process-wide pre-auth limit, else 429 ............ security/access_check.py
    3c.  the backend accepts the token, else 401 / 403 / 503 .. security/access_check.py
    3d.  the per-user rate limit (JWT `sub`), else 429 ........ security/access_check.py
    3e.  chat only: control pre-check, then the history ....... pipeline/chat.py
    3f.  no AWS credentials found at startup: 503 ............. pipeline/steps.py
    3g.  the process-wide model budget, else 429 .............. pipeline/steps.py
    3h.  the user's turn and an agent slot, within the deadline  pipeline/steps.py
    3i.  the agent runs; its errors mapped to HTTP ............ contract/error_mapping.py
    approve only, inside 3h: the approver role (403) and the pending proposal (404),
    in security/access_check.py and pipeline/approval.py
    stream only: `_serve` runs in a background task; the stream opens at the agent's first
    event (after 3h), so every failure before it is the same HTTP answer as /chat; after it,
    `tool` events, pings, and one `final` event (pipeline/chat_stream.py)
    `app.py` `_serve`: any `Problem` becomes a problem details body (`contract/problems.py`),
    then the one log line (`contract/responses.py` `Outcome`).
"""

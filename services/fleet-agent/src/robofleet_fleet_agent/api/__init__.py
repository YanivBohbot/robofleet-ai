"""HTTP layer of the fleet agent: the app, the order of the checks, who may call, the wire format.

    app.py      the FastAPI app: lifespan wiring, the 4 routes, one log line per request
    pipeline/   the ORDER of one request: chat_pipeline.py (shared steps), chat.py (POST /chat),
                chat_stream.py (POST /chat/stream, SSE), approval.py (POST /chat/approve)
    security/   WHO may call and HOW OFTEN: bearer_token, access_check, token_cache, rate_limits
    contract/   WHAT goes over the wire: schemas, request_body, responses, problems,
                error_mapping, stream_events

The step numbers used in the comments (1, 2, 3a to 3i) and the file that owns each step are in
`ARCHITECTURE.md`, section 4.1.
"""

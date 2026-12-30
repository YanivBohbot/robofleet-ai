"""HTTP layer of the fleet agent: one question goes through these files from top to bottom.

    app.py          the FastAPI app: the 4 routes and the error handlers
    resources.py    the long-lived objects (backend client, model, stores, limits), built at startup
    request_log.py  around every request: errors become HTTP answers, one log line is written
    routes/         one recipe per route: question.py, streamed_question.py, decision.py
    security/       WHO may call and HOW OFTEN: bearer_token, access_check, rate_limits
    contract/       WHAT goes over the wire: schemas, request_body, responses, problems,
                    error_mapping, stream_events

The routes call the shared checks, never the other way round, and no two files import each other.
The order of the checks, with the HTTP status of each failure: `ARCHITECTURE.md`, section 4.1.
"""

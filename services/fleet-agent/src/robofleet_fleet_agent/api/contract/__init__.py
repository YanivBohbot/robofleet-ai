"""What goes over the wire: the request and response bodies, the log record and the HTTP errors.

- `schemas.py`: the Pydantic bodies (the dashboard's contract).
- `request_body.py`: the size-capped read and validation of a POST body.
- `responses.py`: the log record (`Outcome`) and the 200 bodies.
- `problems.py`: RFC 9457 problem details.
- `error_mapping.py`: exceptions mapped to their HTTP problem.
- `stream_events.py`: the allow-listed SSE events of the streaming route.

The whole flow, with the file that owns each step, is in `ARCHITECTURE.md`, section 4.1.
"""

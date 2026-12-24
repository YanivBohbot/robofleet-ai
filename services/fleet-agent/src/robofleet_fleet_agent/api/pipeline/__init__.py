"""The order of the steps of one request: the shared steps, then each route's own.

- `chat_pipeline.py`: `ChatPipeline`, steps 1 to 3 and f to i, shared by all routes.
- `chat.py`: the steps of `POST /assistant/v1/chat`.
- `chat_stream.py`: `POST /assistant/v1/chat/stream`, the same steps with live SSE progress.
- `approval.py`: the steps of `POST /assistant/v1/chat/approve` (ADR-0020).
"""

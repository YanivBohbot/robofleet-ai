"""The order of the steps of one request: the shared steps, then each route's own.

- `steps.py`: `ChatPipeline`, steps 1 to 3 and f to i, shared by both routes.
- `chat.py`: the steps of `POST /assistant/v1/chat`.
- `approval.py`: the steps of `POST /assistant/v1/chat/approve` (ADR-0020).

The whole flow, with the file that owns each step, is in `api/__init__.py`.
"""

"""One file per POST route. Each one reads from top to bottom, like a recipe.

- `question.py`: `POST /assistant/v1/chat`.
- `streamed_question.py`: `POST /assistant/v1/chat/stream`, the same question run in a background
  task, with its progress sent live. `live_run.py` is the link between the two.
- `decision.py`: `POST /assistant/v1/chat/approve` (ADR-0020).
- `shared_steps.py`: the steps a question and a decision both need around the agent.
"""

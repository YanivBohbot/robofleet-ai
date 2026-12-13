"""Request and response bodies of `POST /assistant/v1/chat` (same contract as the old service).

Role in the architecture: the public contract with the React dashboard. It is identical to
`services/ai-assistant` so the dashboard works unchanged: `{message, history}` in,
`{answer, refused, tools_used, correlation_id}` out. Unknown fields are refused.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

MAX_BODY_BYTES = 64 * 1024
MAX_MESSAGE_CHARS = 1000
MAX_HISTORY_ITEMS = 10
MAX_HISTORY_CONTENT_CHARS = 4000


class HistoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: Annotated[str, StringConstraints(max_length=MAX_HISTORY_CONTENT_CHARS)]


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: Annotated[
        str,
        StringConstraints(min_length=1, max_length=MAX_MESSAGE_CHARS, pattern=r"\S"),
    ]
    history: list[HistoryItem] = Field(default_factory=list, max_length=MAX_HISTORY_ITEMS)


class ChatResponse(BaseModel):
    answer: str
    refused: bool
    tools_used: list[str]
    correlation_id: str

"""Request and response bodies of `POST /assistant/v1/chat` (the dashboard's chat contract).

Role in the architecture: the public contract with the React dashboard
(`apps/frontend/src/assistant/chatApi.ts` is coded against it): `{message, history}` in,
`{answer, refused, tools_used, correlation_id}` out. Unknown fields are refused. The bodies are
validated in step 3a (`contract/request_body.py`) and built by `contract/responses.py`.
With the server-side memory on (the default, ADR-0019), `history` is still accepted (the current
dashboard sends it) but ignored: the conversation comes from the caller's memory.

Maintenance copilot (ADR-0020), additive so the current dashboard keeps working:
- a chat answer may carry `needs_approval` (absent otherwise): a proposed work order waiting for
  a human, with the opaque `interrupt_id` to send back;
- `POST /assistant/v1/chat/approve` takes `ApprovalRequest {interrupt_id, decision}` and answers
  a `ChatResponse` (the agent's answer after the decision).

Contents:
- `MAX_BODY_BYTES`, `MAX_MESSAGE_CHARS`, `MAX_HISTORY_ITEMS`, `MAX_HISTORY_CONTENT_CHARS`: the
  input bounds.
- `HistoryItem`: one client-supplied turn of the history.
- `ChatRequest`: the chat body, `{message, history}`.
- `NeedsApproval`: a pending proposal, as a chat answer shows it.
- `DecisionOutcome`: what the approve route did, from the tool's own record.
- `ChatResponse`: the 200 body of both routes.
- `ApprovalRequest`: the approve body, `{interrupt_id, decision}`.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

MAX_BODY_BYTES = 64 * 1024
MAX_MESSAGE_CHARS = 1000
MAX_HISTORY_ITEMS = 10
MAX_HISTORY_CONTENT_CHARS = 4000


class HistoryItem(BaseModel):
    """One client-supplied turn of the conversation history."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: Annotated[str, StringConstraints(max_length=MAX_HISTORY_CONTENT_CHARS)]


class ChatRequest(BaseModel):
    """The body of `POST /assistant/v1/chat`."""

    model_config = ConfigDict(extra="forbid")

    message: Annotated[
        str,
        StringConstraints(min_length=1, max_length=MAX_MESSAGE_CHARS, pattern=r"\S"),
    ]
    history: list[HistoryItem] = Field(default_factory=list, max_length=MAX_HISTORY_ITEMS)


class NeedsApproval(BaseModel):
    """A proposed work order waiting for a human decision (ADR-0020)."""

    interrupt_id: str
    robot_id: str
    summary: str
    priority: Literal["low", "medium", "high"]


class DecisionOutcome(BaseModel):
    """What the approve route DID (ADR-0020), from the proposal tool's own record, never from
    the model's text: show THIS to the user, the `answer` is only the model's wording."""

    decision: Literal["approve", "reject"]
    robot_id: str
    # True: the work order row exists (inserted now, or by an earlier run of this approval).
    # False: a reject, or an approval whose insert failed (nothing written; ask for a new one).
    work_order_created: bool


class ChatResponse(BaseModel):
    """The 200 body of both POST routes."""

    answer: str
    refused: bool
    tools_used: list[str]
    correlation_id: str
    needs_approval: NeedsApproval | None = None  # left out of the JSON when None
    decision_outcome: DecisionOutcome | None = None  # approve route only; left out when None


class ApprovalRequest(BaseModel):
    """The body of `POST /assistant/v1/chat/approve`."""

    model_config = ConfigDict(extra="forbid")

    # Strands' interrupt id, e.g. "v1:tool_call:<toolUseId>:<uuid>": opaque, but bounded and
    # limited to the characters it uses, since it is client input.
    interrupt_id: Annotated[
        str, StringConstraints(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9:._-]+$")
    ]
    decision: Literal["approve", "reject"]

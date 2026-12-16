"""What a chat request reports: the log record (`Outcome`) and the 200 bodies of both routes.

Role in the architecture: the output side of `pipeline/steps.py`. `api/app.py` writes the
`Outcome` as its one log line per request (never the message, the answer or the token);
`ok_response` fills it for a 200 and builds the JSON body. A pending proposal is shown as its
Strands interrupt id and reason (`needs_approval`), and an applied decision only from the tool's
own record (`decision_outcome`, `FleetRequest.decision`), never from the model's text (ADR-0020).

Contents:
- `Outcome`: the log record every step fills; `record_run` copies a run's stop reason and tokens.
- `ok_response`: marks the `Outcome` as a 200 and returns the JSON body.
- `run_response`: the body of a finished run (answer, and a pending proposal if any).
- `needs_approval`: a Strands interrupt as the API shows it.
- `decision_outcome`: the tool's record of an applied decision (None if none was applied).
"""

from dataclasses import dataclass, field

from fastapi.responses import JSONResponse
from strands.interrupt import Interrupt

from ...agents.answer import AgentAnswer
from ...context.request_context import FleetRequest
from .schemas import ChatResponse, DecisionOutcome, NeedsApproval


@dataclass
class Outcome:
    """What the request log line reports (never the message, the answer or the token)."""

    status: int = 500
    outcome: str = "error"
    refused: bool | None = None
    tools_used: list[str] = field(default_factory=list)
    caller: str | None = None
    error_class: str | None = None
    stage: str = "auth"
    slot_wait_ms: float | None = None
    stop_reason: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    memory: bool | None = None  # True when the run used the server-side memory
    decision: str | None = None  # approve or reject, on the approval route only

    def record_run(self, result: AgentAnswer) -> None:
        """The stop reason and token counts of a finished agent run."""
        self.stop_reason = result.stop_reason
        self.input_tokens = result.input_tokens
        self.output_tokens = result.output_tokens
        self.cache_read_tokens = result.cache_read_tokens
        self.cache_write_tokens = result.cache_write_tokens


def ok_response(
    correlation_id: str, outcome: Outcome, body: ChatResponse, *, result: str
) -> JSONResponse:
    """Mark the `Outcome` as a 200 with `result`, and return the JSON body."""
    outcome.status = 200
    outcome.outcome = result
    outcome.refused = body.refused
    outcome.tools_used = body.tools_used
    # `exclude_none`: `needs_approval` is left out of an ordinary answer (the old contract).
    return JSONResponse(
        body.model_dump(exclude_none=True), headers={"X-Correlation-Id": correlation_id}
    )


def run_response(
    result: AgentAnswer, correlation_id: str, decision_outcome: DecisionOutcome | None = None
) -> ChatResponse:
    """The body of a finished run: the answer, plus a pending proposal if it made one."""
    return ChatResponse(
        answer=result.answer,
        refused=result.refused,
        tools_used=result.tools_used,
        correlation_id=correlation_id,
        needs_approval=None if result.approval is None else needs_approval(result.approval),
        decision_outcome=decision_outcome,
    )


def needs_approval(interrupt: Interrupt) -> NeedsApproval:
    """The Strands interrupt as the API shows it: its opaque id and its `reason` (the proposal)."""
    return NeedsApproval.model_validate({"interrupt_id": interrupt.id, **interrupt.reason})


def decision_outcome(fleet_request: FleetRequest) -> DecisionOutcome | None:
    """The tool's record of what it did (None if the tool did not get to apply a decision)."""
    decided = fleet_request.decision
    if decided is None:
        return None
    return DecisionOutcome(
        decision=decided.decision,
        robot_id=decided.robot_id,
        work_order_created=decided.work_order_created,
    )

"""The 200 bodies of the POST routes.

`ok_response` also notes the answer in the request's log line (`monitoring/request_log.py`).

- A pending proposal is shown as its Strands `Interrupt` id and reason (`needs_approval`).
- An applied decision comes only from the tool's own record (`decision_outcome`,
  `FleetRequest.decision`), never from the model's text (ADR-0020).
"""

from fastapi.responses import JSONResponse
from strands.interrupt import Interrupt

from ...agent.answer import AgentAnswer
from ...monitoring.request_log import RequestLog
from ...tools.fleet_request import FleetRequest
from .schemas import ChatResponse, DecisionOutcome, NeedsApproval


def ok_response(log: RequestLog, body: ChatResponse, *, outcome: str) -> JSONResponse:
    """The 200 answer. `outcome`: its label in the log line."""
    log.record_answer(outcome=outcome, refused=body.refused, tools_used=body.tools_used)
    # `exclude_none`: `needs_approval` is left out of an ordinary answer (the old contract).
    return JSONResponse(
        body.model_dump(exclude_none=True), headers={"X-Correlation-Id": log.correlation_id}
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

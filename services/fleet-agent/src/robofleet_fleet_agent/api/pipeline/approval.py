"""`POST /assistant/v1/chat/approve` (ADR-0020): a human's decision on a pending proposal.

The ONLY place a human decision enters the agent, called by `ChatPipeline.decide`. It runs the
shared steps (1, 2, 3a to 3d, f to h), then, holding the user's lock: the approver role for
`approve` only (else 403), the proposal pending in the CALLER's own memory (else 404, so another
user's id leaks nothing), and the agent's resume with the decision.

- `decision_outcome` comes from the tool's own record, never from the model's text.
- A run that fails, or ends on a limit, AFTER the decision was applied still answers 200 with that
  outcome and a fixed text: a retry would find nothing pending (404) while the work order exists.
- A run that fails BEFORE it answers the error, and the proposal is still pending
  (`agents/run_agent.py`). A run that ends normally without a decision (the access check answered
  403 or 404) consumes the proposal: 200 without `decision_outcome`, logged `decision_not_applied`.
"""

from typing import TYPE_CHECKING

from fastapi import Request
from fastapi.responses import JSONResponse

from ...agents.answer import AgentAnswer
from ...agents.approval_state import UnknownApprovalError
from ...agents.run_agent import resume_fleet_agent
from ...context.request_context import Decision, FleetRequest
from ...guardrails.fixed_answers import decision_answer
from ..contract.problems import Problem
from ..contract.request_body import parse_body
from ..contract.responses import decision_outcome, ok_response, run_response
from ..contract.schemas import ApprovalRequest, ChatResponse
from ..security.rate_limits import jwt_subject

if TYPE_CHECKING:  # type-only: `steps` imports this module at runtime
    from .chat_pipeline import Call, ChatPipeline

NOT_FOUND_DETAIL = "No pending maintenance proposal has this id."


async def decide(pipeline: "ChatPipeline", request: Request, call: "Call") -> JSONResponse:
    """Steps 3a to 3i of a decision (1 and 2 already passed in `ChatPipeline._guarded`)."""
    token, correlation_id, outcome = call.token, call.correlation_id, call.outcome
    outcome.stage = "body"
    body = await parse_body(request, ApprovalRequest)
    approve = body.decision == "approve"
    outcome.decision = body.decision

    await pipeline.access.authenticate(token, call.caller, correlation_id, outcome)
    subject = jwt_subject(token)
    memory = pipeline.memory
    if memory is None or subject is None:
        # Without the memory no proposal can be pending (the tool is not even offered).
        raise Problem(404, NOT_FOUND_DETAIL, outcome="approval_not_found")
    # Resuming calls the model once (it reports the outcome): counted like a chat run.
    model = pipeline.model_within_budget(outcome, log_missing=False)

    outcome.memory = True
    session_manager = memory.session_manager(subject)
    fleet_request = pipeline.new_fleet_request(token, correlation_id)
    fleet_request.may_approve = approve  # approve: `run` checks the role first, in the lock

    async def run(deadline_s: float) -> AgentAnswer:
        """The approver check (approve only), then the resume (`ChatPipeline.run_with_limits`)."""
        if approve:  # inside the user's lock, right before the resume (`security/access_check.py`)
            await pipeline.access.check_approver(token, subject, correlation_id, outcome)
        return await resume_fleet_agent(
            model,
            interrupt_id=body.interrupt_id,
            approve=approve,
            request=fleet_request,
            deadline_s=deadline_s,
            session_manager=session_manager,
            mcp_tools=pipeline.mcp_tools,
        )

    try:
        result = await pipeline.run_with_limits(run, fleet_request, memory.hold(subject), call)
    except UnknownApprovalError as error:
        raise Problem(404, NOT_FOUND_DETAIL, outcome="approval_not_found") from error
    except Problem as problem:
        decided = fleet_request.decision
        if decided is None:
            raise  # nothing was decided: the error stands
        return _decided_after_error(decided, fleet_request, problem.outcome, call)
    outcome.record_run(result)
    if fleet_request.decision is not None and not result.complete:
        # A limit ended the run: "I could not finish" would hide that the decision was applied.
        return _decided_after_error(fleet_request.decision, fleet_request, "incomplete", call)
    return ok_response(
        correlation_id,
        outcome,
        run_response(result, correlation_id, decision_outcome(fleet_request)),
        result=_log_label(result, fleet_request.decision),
    )


def _log_label(result: AgentAnswer, decided: Decision | None) -> str:
    """The request log's outcome: what was applied, not what the request asked for."""
    if result.approval is not None:
        return "needs_approval"
    return "decision_not_applied" if decided is None else _applied_label(decided)


def _applied_label(decided: Decision) -> str:
    """`approved` only when the row exists: an approved insert can still fail."""
    if decided.decision == "reject":
        return "rejected"
    return "approved" if decided.work_order_created else "approved_not_saved"


def _decided_after_error(
    decided: Decision, fleet_request: FleetRequest, reason: str, call: "Call"
) -> JSONResponse:
    """The decision was applied, then the run did not finish: report the decision instead.

    `reason`: what stopped the run, for the log line (a problem's outcome, or "incomplete")."""
    correlation_id, outcome = call.correlation_id, call.outcome
    outcome.stage = f"after_decision:{reason}"
    return ok_response(
        correlation_id,
        outcome,
        ChatResponse(
            answer=decision_answer(decided.summary, decided.work_order_created),
            refused=False,
            tools_used=fleet_request.tools_used,
            correlation_id=correlation_id,
            decision_outcome=decision_outcome(fleet_request),
        ),
        result=f"{_applied_label(decided)}_after_error",
    )

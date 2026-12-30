"""`POST /assistant/v1/chat/approve` (ADR-0020): a human's decision on a pending proposal.

The ONLY place a human decision enters the agent. Read `apply_decision` from top to bottom: the
same checks as a question, then, holding the user's lock, the approver role for `approve` only
(else 403) and the agent's resume. The proposal must be pending in the CALLER's own memory (else
404, so another user's id leaks nothing).

- `decision_outcome` comes from the tool's own record, never from the model's text.
- A run that fails, or ends on a limit, AFTER the decision was applied still answers 200 with that
  outcome and a fixed text: a retry would find nothing pending (404) while the work order exists.
- A run that fails BEFORE it answers the error, and the proposal is still pending
  (`agent/run_agent.py`). A run that ends normally without a decision (the access check answered
  403 or 404) consumes the proposal: 200 without `decision_outcome`, logged `decision_not_applied`.
"""

from fastapi import Request
from fastapi.responses import JSONResponse

from ...agent.answer import AgentAnswer
from ...agent.pending_proposals import UnknownApprovalError
from ...agent.run_agent import resume_fleet_agent
from ...monitoring.request_log import RequestLog
from ...safety.fixed_answers import decision_answer
from ...tools.fleet_request import Decision, FleetRequest
from ..contract.problems import Problem
from ..contract.request_body import parse_body
from ..contract.responses import decision_outcome, ok_response, run_response
from ..contract.schemas import ApprovalRequest, ChatResponse
from ..resources import Resources
from ..security.access_check import check_approver, check_token, check_user
from .shared_steps import (
    agent_time_left_s,
    agent_turn,
    model_within_budget,
    overall_deadline,
    record_run,
)

NOT_FOUND_DETAIL = "No pending maintenance proposal has this id."


async def apply_decision(request: Request, log: RequestLog) -> JSONResponse:
    resources: Resources = request.app.state.resources
    token = check_token(request, resources, log)

    async with overall_deadline(resources.overall_timeout_s) as ends_at:
        log.stage = "body"
        body = await parse_body(request, ApprovalRequest)
        approve = body.decision == "approve"
        log.decision = body.decision

        user_id, role = await check_user(token, resources, log)

        # Resuming calls the model once (it reports the outcome): counted like a question.
        model = model_within_budget(resources, log_missing=False)

        fleet_request = resources.new_fleet_request(token, log.correlation_id, user_id, role)
        try:
            async with agent_turn(user_id, resources, log):
                if approve:  # the role NOW, right before the resume: it may have changed
                    await check_approver(token, resources, log)
                    fleet_request.may_approve = True  # the tool's own lock, opened only here
                result = await resume_fleet_agent(
                    model,
                    interrupt_id=body.interrupt_id,
                    approve=approve,
                    request=fleet_request,
                    deadline_s=agent_time_left_s(ends_at),
                    session_manager=resources.memory.session_manager(user_id),
                    mcp_tools=resources.mcp_tools,
                )
        except UnknownApprovalError as error:
            raise Problem(404, NOT_FOUND_DETAIL, outcome="approval_not_found") from error
        except Problem as problem:
            if fleet_request.decision is None:
                raise  # nothing was decided: the error stands
            log.error_class = problem.error_class
            return _decided_after_error(fleet_request.decision, fleet_request, problem.outcome, log)

        record_run(log, result)
        if fleet_request.decision is not None and not result.complete:
            # A limit ended the run: "I could not finish" would hide that the decision was applied.
            return _decided_after_error(fleet_request.decision, fleet_request, "incomplete", log)
        return ok_response(
            log,
            run_response(result, log.correlation_id, decision_outcome(fleet_request)),
            outcome=_log_label(result, fleet_request.decision),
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
    decided: Decision, fleet_request: FleetRequest, reason: str, log: RequestLog
) -> JSONResponse:
    """The decision was applied, then the run did not finish: report the decision instead.

    `reason`: what stopped the run, for the log line (a problem's outcome, or "incomplete")."""
    log.stage = f"after_decision:{reason}"
    body = ChatResponse(
        answer=decision_answer(decided.summary, decided.work_order_created),
        refused=False,
        tools_used=fleet_request.tools_used,
        correlation_id=log.correlation_id,
        decision_outcome=decision_outcome(fleet_request),
    )
    return ok_response(log, body, outcome=f"{_applied_label(decided)}_after_error")

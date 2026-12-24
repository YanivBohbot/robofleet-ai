"""`POST /assistant/v1/chat/approve` (ADR-0020): a human's decision on a pending proposal.

Role in the architecture: the ONLY place a human decision enters the agent, called by
`ChatPipeline.decide`. It runs steps 1, 2, 3a to 3d and f to h of `pipeline/steps.py`, then,
holding the user's lock: for `approve` only, the backend's role check
(`security/access_check.py`, else 403); the proposal must be pending in the CALLER's memory,
else 404 (another user's id is simply not there: nothing leaks); the agent resumes with the
decision. `decision_outcome` comes from the tool's record, never the model's text. If the run
fails AFTER the decision was applied, the answer is still 200 with it and a fixed text: a retry
would find nothing pending (404) while the work order exists.

Contents:
- `NOT_FOUND_DETAIL`: the 404 detail when no proposal with this id is pending.
- `decide`: the steps of a decision (body, access, budget, role check, resume, 200).
- `_decided_after_error`: the 200 answer when the decision was applied and the run then failed.
"""

from typing import TYPE_CHECKING

from fastapi import Request
from fastapi.responses import JSONResponse

from ...agents.answer import AgentAnswer
from ...agents.approval_state import UnknownApprovalError
from ...agents.fleet_assistant import resume_fleet_agent
from ...context.request_context import Decision, FleetRequest
from ...guardrails.fixed_answers import decision_answer
from ...tools.registry import PROPOSAL_TOOL
from ..contract.problems import Problem
from ..contract.request_body import parse_body
from ..contract.responses import decision_outcome, ok_response, run_response
from ..contract.schemas import ApprovalRequest, ChatResponse
from ..security.rate_limits import jwt_subject

if TYPE_CHECKING:  # type-only: `steps` imports this module at runtime
    from .steps import Call, ChatPipeline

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
        """The approver check (approve only), then the resume; run by `ChatPipeline.run_agent`."""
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
        result = await pipeline.run_agent(run, fleet_request, memory.hold(subject), call)
    except UnknownApprovalError as error:
        raise Problem(404, NOT_FOUND_DETAIL, outcome="approval_not_found") from error
    except Problem as problem:
        decided = fleet_request.decision
        if decided is None:
            raise  # nothing was decided: the error stands
        return _decided_after_error(decided, fleet_request, problem, call)
    outcome.record_run(result)
    return ok_response(
        correlation_id,
        outcome,
        run_response(result, correlation_id, decision_outcome(fleet_request)),
        result="needs_approval" if result.approval is not None else f"{body.decision}d",
    )


def _decided_after_error(
    decided: Decision, fleet_request: FleetRequest, problem: Problem, call: "Call"
) -> JSONResponse:
    """The decision was applied, then the run failed: report the decision, not an error."""
    correlation_id, outcome = call.correlation_id, call.outcome
    outcome.stage = f"after_decision:{problem.outcome}"
    return ok_response(
        correlation_id,
        outcome,
        ChatResponse(
            answer=decision_answer(decided.summary, decided.work_order_created),
            refused=False,
            tools_used=[PROPOSAL_TOOL.tool_name],
            correlation_id=correlation_id,
            decision_outcome=decision_outcome(fleet_request),
        ),
        result=f"{decided.decision}d_after_error",
    )

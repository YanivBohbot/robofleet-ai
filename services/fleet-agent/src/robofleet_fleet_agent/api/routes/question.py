"""`POST /assistant/v1/chat`: a question, answered by the agent.

Read `answer_question` from top to bottom. The order keeps the service cheap and safe: the cheap
checks first, the backend before any model call, the agent last.

- The conversation comes from the user's memory (ADR-0019), keyed by the user id the backend gave.
- A maintenance proposal (ADR-0020) comes back as `needs_approval`; one still pending: 409.
- The streaming route calls the same function with a `LiveRun` (`routes/live_run.py`), which
  follows the run and can stop it.
"""

from fastapi import Request
from fastapi.responses import JSONResponse

from ...agent.answer import AgentAnswer
from ...agent.run_agent import run_fleet_agent, run_tool_names
from ...monitoring.request_log import RequestLog
from ...safety.fixed_answers import refusal_answer
from ...safety.preference_request import requested_preferences
from ...safety.refusal import is_control_request
from ..contract.request_body import parse_body
from ..contract.responses import ok_response, run_response
from ..contract.schemas import ChatRequest, ChatResponse
from ..resources import Resources
from ..security.access_check import check_token, check_user
from .live_run import LiveRun
from .shared_steps import (
    agent_time_left_s,
    agent_turn,
    model_within_budget,
    overall_deadline,
    record_run,
)


async def answer_question(
    request: Request, log: RequestLog, live: LiveRun | None = None
) -> JSONResponse:
    resources: Resources = request.app.state.resources
    token = check_token(request, resources, log)

    async with overall_deadline(resources.overall_timeout_s) as ends_at:
        log.stage = "body"
        message = (await parse_body(request, ChatRequest)).message

        user_id, role = await check_user(token, resources, log)

        log.stage = "guardrail"
        if is_control_request(message):  # "stop robot 3": a fixed refusal, without the model
            refusal = ChatResponse(
                answer=refusal_answer(message),
                refused=True,
                tools_used=[],
                correlation_id=log.correlation_id,
            )
            return ok_response(log, refusal, outcome="refused_precheck")

        # After the refusal, which costs nothing and is not counted.
        model = model_within_budget(resources, log_missing=True)

        fleet_request = resources.new_fleet_request(token, log.correlation_id, user_id, role)
        fleet_request.preference_fields = requested_preferences(message)
        if live is not None:
            live.allow(run_tool_names(fleet_request, resources.mcp_tools))

        async with agent_turn(user_id, resources, log):
            result = await run_fleet_agent(
                model,
                message=message,
                request=fleet_request,
                deadline_s=agent_time_left_s(ends_at),
                session_manager=resources.memory.session_manager(user_id),
                mcp_tools=resources.mcp_tools,
                on_event=None if live is None else live.on_event,
                cancel_signal=None if live is None else live.cancel,
            )

        record_run(log, result)
        return ok_response(
            log,
            run_response(result, log.correlation_id),
            outcome=_result_kind(result, streamed=live is not None),
        )


def _result_kind(result: AgentAnswer, *, streamed: bool) -> str:
    """The `outcome` label of a finished run in the request log line."""
    if streamed and result.stop_reason == "cancelled":
        # A deadline cancellation raised a 504 before this (`agent/run_agent.py`), and
        # a timer that fires after a disconnect does not count (`agent/limits.py`): what
        # is left is a client that left (strands 1.70.0 `StopReason` "cancelled"). A run cancelled
        # by `drain_streams` at shutdown gets the same label.
        return "client_disconnected"
    if result.approval is not None:
        return "needs_approval"
    if result.refused:
        return "refused_model"
    if result.complete:
        return "answered"
    return "incomplete"

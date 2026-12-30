"""`POST /assistant/v1/chat`: a question, answered by the agent after the shared checks.

The chat-specific steps of `pipeline/chat_pipeline.py` (3a, 3e, then f to i), called by
`ChatPipeline.chat`. Step 3e is the deterministic control pre-check (`guardrails/refusal.py`).

- The conversation comes from the user's memory (ADR-0019), keyed by the user id the backend gave;
  one user's runs take turns (a per-user lock).
- A maintenance proposal (ADR-0020) comes back as `needs_approval`; one still pending: 409.
- The streaming route runs these same steps; it only adds `on_event`, `cancel_signal` and
  `on_tools` (the run's tool names, so progress never shows a tool the run was not given).
"""

import threading
from collections.abc import Callable
from typing import TYPE_CHECKING

from fastapi import Request
from fastapi.responses import JSONResponse

from ...agents.answer import AgentAnswer
from ...agents.run_agent import StreamEventHandler, run_fleet_agent, run_tool_names
from ...guardrails.fixed_answers import refusal_answer
from ...guardrails.preference_request import requested_preferences
from ...guardrails.refusal import is_control_request
from ..contract.request_body import parse_body
from ..contract.responses import ok_response, run_response
from ..contract.schemas import ChatRequest, ChatResponse

if TYPE_CHECKING:  # type-only: `steps` imports this module at runtime
    from .chat_pipeline import Call, ChatPipeline


async def answer(
    pipeline: "ChatPipeline",
    request: Request,
    call: "Call",
    *,
    on_event: StreamEventHandler | None = None,
    cancel_signal: threading.Event | None = None,
    on_tools: Callable[[frozenset[str]], None] | None = None,
) -> JSONResponse:
    """Steps 3a to 3i of a chat question (1 and 2 already passed in `ChatPipeline._guarded`).

    `on_event`, `cancel_signal`, `on_tools`: set by the streaming route only (module header)."""
    correlation_id, outcome = call.correlation_id, call.outcome
    outcome.stage = "body"
    message = (await parse_body(request, ChatRequest)).message

    subject, role = await pipeline.access.authenticate(call.token, correlation_id, outcome)

    outcome.stage = "guardrail"
    if is_control_request(message):
        return _precheck_refusal(message, call)

    # Cost ceiling of the process; a pre-check refusal costs nothing and is not counted.
    model = pipeline.model_within_budget(outcome, log_missing=True)

    fleet_request = pipeline.new_fleet_request(call, subject, role)
    fleet_request.preference_fields = requested_preferences(message)
    if on_tools is not None:
        on_tools(run_tool_names(fleet_request, pipeline.mcp_tools))

    async def run() -> AgentAnswer:
        """One agent run on this question, within the deadline (`run_with_limits`)."""
        return await run_fleet_agent(
            model,
            message=message,
            request=fleet_request,
            deadline_s=call.agent_time_left_s(),
            session_manager=pipeline.memory.session_manager(subject),
            mcp_tools=pipeline.mcp_tools,
            on_event=on_event,
            cancel_signal=cancel_signal,
        )

    result = await pipeline.run_with_limits(run, pipeline.memory.hold(subject), call)
    outcome.record_run(result)
    body = run_response(result, correlation_id)
    streamed = cancel_signal is not None
    return ok_response(
        correlation_id, outcome, body, result=_result_kind(result, streamed=streamed)
    )


def _precheck_refusal(message: str, call: "Call") -> JSONResponse:
    """Step 3e: the fixed refusal of a clear control request, without the model."""
    body = ChatResponse(
        answer=refusal_answer(message),
        refused=True,
        tools_used=[],
        correlation_id=call.correlation_id,
    )
    return ok_response(call.correlation_id, call.outcome, body, result="refused_precheck")


def _result_kind(result: AgentAnswer, *, streamed: bool = False) -> str:
    """The `outcome` label of a finished run in the request log line."""
    if streamed and result.stop_reason == "cancelled":
        # A deadline cancellation raised a 504 before this (`agents/run_agent.py`), and
        # a timer that fires after a disconnect does not count (`resilience/limits.py`): what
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

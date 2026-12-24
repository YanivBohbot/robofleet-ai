"""`POST /assistant/v1/chat`: a question, answered by the agent after the shared checks.

Role in the architecture: the chat-specific steps of `pipeline/steps.py` (3a, 3e, then f to i
through the pipeline), called by `ChatPipeline.chat`. Step e is the deterministic control
pre-check (`guardrails/refusal.py`): a clear control request gets a fixed refusal without the
model. Client history: control turns dropped. Memory on (ADR-0019): the client history is
ignored, the memory is keyed by the `sub` of the token the backend accepted in step c, and the
caller's runs take turns (a per-user lock). A maintenance proposal (ADR-0020) comes back as
`needs_approval`; one still pending: 409.

The streaming route (`pipeline/chat_stream.py`) runs these same steps: it only adds `on_event`
and `cancel_signal`, which go to the agent run unchanged (`agents/fleet_assistant.py`), and
`on_tools`, told the run's tool names once they are known (`run_tool_names`, the same rule as
the agent's), so the progress events never show a tool this run was not given.

Contents:
- `answer`: steps 3a to 3i of a chat question (body, access, pre-check, budget, run, 200).
- `_precheck_refusal`: the fixed 200 refusal of step 3e.
- `_result_kind`: the `outcome` label of a finished run in the request log line
  (`client_disconnected` when a streaming client left before the end).
- `_conversation`: the history to send, the memory session (or None) and the per-user lock.
"""

import threading
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, nullcontext
from typing import TYPE_CHECKING

from fastapi import Request
from fastapi.responses import JSONResponse
from strands.session import SnapshotSessionManager

from ...agents.answer import AgentAnswer
from ...agents.fleet_assistant import StreamEventHandler, run_fleet_agent, run_tool_names
from ...context.conversation import HistoryRole
from ...guardrails.fixed_answers import refusal_answer
from ...guardrails.refusal import drop_control_turns, is_control_request
from ...memory.conversation_memory import ConversationMemory
from ..contract.request_body import parse_body
from ..contract.responses import ok_response, run_response
from ..contract.schemas import ChatRequest, ChatResponse
from ..security.rate_limits import jwt_subject

if TYPE_CHECKING:  # type-only: `steps` imports this module at runtime
    from .steps import Call, ChatPipeline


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
    token, correlation_id, outcome = call.token, call.correlation_id, call.outcome
    outcome.stage = "body"
    chat_request = await parse_body(request, ChatRequest)
    message = chat_request.message

    await pipeline.access.authenticate(token, call.caller, correlation_id, outcome)

    outcome.stage = "guardrail"
    if is_control_request(message):
        return _precheck_refusal(message, call)

    # Cost ceiling of the process; a pre-check refusal costs nothing and is not counted.
    model = pipeline.model_within_budget(outcome, log_missing=True)

    history, session_manager, user_lock = _conversation(pipeline.memory, chat_request, token)
    outcome.memory = session_manager is not None
    fleet_request = pipeline.new_fleet_request(token, correlation_id)
    if on_tools is not None:
        on_tools(run_tool_names(fleet_request, session_manager, pipeline.mcp_tools))

    async def run(deadline_s: float) -> AgentAnswer:
        """One agent run on this question; run by `ChatPipeline.run_agent` within the deadline."""
        return await run_fleet_agent(
            model,
            message=message,
            history=history,
            request=fleet_request,
            deadline_s=deadline_s,
            session_manager=session_manager,
            mcp_tools=pipeline.mcp_tools,
            on_event=on_event,
            cancel_signal=cancel_signal,
        )

    result = await pipeline.run_agent(run, fleet_request, user_lock, call)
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
        # A deadline cancellation raised a 504 before this (`agents/fleet_assistant.py`), and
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


def _conversation(
    memory: ConversationMemory | None, chat_request: ChatRequest, token: str
) -> tuple[
    list[tuple[HistoryRole, str]],
    SnapshotSessionManager | None,
    AbstractAsyncContextManager[None],
]:
    """The history to send, the memory session (or None) and the per-user lock to hold."""
    if memory is None:
        # Client-supplied: a forged control request (or a forged "done" reply) never reaches
        # the model.
        history = drop_control_turns([(item.role, item.content) for item in chat_request.history])
        return history, None, nullcontext()
    # Memory on: the client history is ignored (it could be forged), whatever happens next.
    subject = jwt_subject(token)
    if subject is None:
        # No `sub` to key a memory on (the backend's tokens always have one): no history.
        return [], None, nullcontext()
    return [], memory.session_manager(subject), memory.hold(subject)

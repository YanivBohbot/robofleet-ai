"""`POST /assistant/v1/chat`: a question, answered by the agent after the shared checks.

Role in the architecture: the chat-specific steps of `pipeline/steps.py` (3a, 3e, then f to i
through the pipeline), called by `ChatPipeline.chat`. Step e is the deterministic control
pre-check (`guardrails/refusal.py`): a clear control request gets a fixed refusal without the
model. Client history: control turns dropped. Memory on (ADR-0019): the client history is
ignored, the memory is keyed by the `sub` of the token the backend accepted in step c, and the
caller's runs take turns (a per-user lock). A maintenance proposal (ADR-0020) comes back as
`needs_approval`; one still pending: 409.

Contents:
- `answer`: steps 3a to 3i of a chat question (body, access, pre-check, budget, run, 200).
- `_result_kind`: the `outcome` label of a finished run in the request log line.
- `_conversation`: the history to send, the memory session (or None) and the per-user lock.
"""

from contextlib import AbstractAsyncContextManager, nullcontext
from typing import TYPE_CHECKING

from fastapi import Request
from fastapi.responses import JSONResponse
from strands.session import SnapshotSessionManager

from ...agents.answer import AgentAnswer
from ...agents.fleet_assistant import run_fleet_agent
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


async def answer(pipeline: "ChatPipeline", request: Request, call: "Call") -> JSONResponse:
    """Steps 3a to 3i of a chat question (1 and 2 already passed in `ChatPipeline._guarded`)."""
    token, correlation_id, outcome = call.token, call.correlation_id, call.outcome
    outcome.stage = "body"
    chat_request = await parse_body(request, ChatRequest)
    message = chat_request.message

    await pipeline.access.authenticate(token, call.caller, correlation_id, outcome)

    outcome.stage = "guardrail"
    if is_control_request(message):
        return ok_response(
            correlation_id,
            outcome,
            ChatResponse(
                answer=refusal_answer(message),
                refused=True,
                tools_used=[],
                correlation_id=correlation_id,
            ),
            result="refused_precheck",
        )

    # Cost ceiling of the process; a pre-check refusal costs nothing and is not counted.
    model = pipeline.model_within_budget(outcome, log_missing=True)

    history, session_manager, user_lock = _conversation(pipeline.memory, chat_request, token)
    outcome.memory = session_manager is not None
    fleet_request = pipeline.new_fleet_request(token, correlation_id)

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
        )

    result = await pipeline.run_agent(run, fleet_request, user_lock, call)
    outcome.record_run(result)
    body = run_response(result, correlation_id)
    return ok_response(correlation_id, outcome, body, result=_result_kind(result))


def _result_kind(result: AgentAnswer) -> str:
    """The `outcome` label of a finished run in the request log line."""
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

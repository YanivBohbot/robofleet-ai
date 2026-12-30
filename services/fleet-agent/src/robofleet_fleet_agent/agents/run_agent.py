"""Run the fleet agent: answer one question, or resume a proposal with a human's decision.

Called by `api/pipeline/chat.py` and `api/pipeline/approval.py` once the request passed every
check. The agent comes from `agents/build_agent.py`; the result is read by `agents/answer.py`.

Strands concept: one run iterates `agent.stream_async(...)` to its end and reads the
`AgentResult` from the last event, which is what `invoke_async` does inside (strands 1.70.0,
`strands/agent/agent.py`). The caller's token travels in `invocation_state`, never in a message.
A decision resumes an interrupt with `interruptResponse` content, as the docs' "Interrupts"
page shows (strandsagents.com).

- The streaming route adds `on_event` (sees every event, forwards none) and its `cancel_signal`.
- Errors: model errors propagate (503), a backend failure in a tool is re-raised (401 / 503), a
  deadline becomes `AgentDeadlineExceededError` (504). Interrupt details: ARCHITECTURE.md 4.6.
- An answer cut at the output-token limit is not an error: it ends the run like the other limits.
- A decision that fails before it is applied is undone in the memory (`take_snapshot`, then
  `load_snapshot`): the proposal stays pending.
"""

import contextlib
import functools
import threading
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from typing import Any, cast

from strands import Agent, Snapshot
from strands.agent import AgentResult
from strands.models import Model
from strands.session import SnapshotSessionManager
from strands.types.agent import AgentInput
from strands.types.exceptions import MaxTokensReachedException
from strands.types.interrupt import InterruptResponseContent
from strands.types.tools import AgentTool

from ..config.json_logs import get_logger
from ..context.conversation import HistoryRole, history_to_messages
from ..context.request_context import INVOCATION_STATE_KEY, FleetRequest
from ..resilience.limits import Deadline, request_limits
from ..tools.registry import allowed_tool_names
from ..tools.sql.propose_maintenance import APPROVE, APPROVER_ROLES, REJECT
from .answer import AgentAnswer, answer_from_result
from .approval_state import ApprovalPendingError, UnknownApprovalError, pending_approvals
from .build_agent import build_fleet_agent, build_remembering_agent

_log = get_logger("memory")

# Called with each event `Agent.stream_async` yields (a dict; never forwarded as is: some events
# carry the invocation state, hence the caller's token).
StreamEventHandler = Callable[[Mapping[str, Any]], None]


class AgentDeadlineExceededError(Exception):
    """The per-request deadline cancelled the run (the API answers 504)."""


def can_propose(request: FleetRequest, session_manager: SnapshotSessionManager | None) -> bool:
    """The user can approve it, it survives the request (memory on), and it has a store."""
    return (
        request.role in APPROVER_ROLES
        and session_manager is not None
        and request.work_orders is not None
    )


def can_set_preferences(
    request: FleetRequest, session_manager: SnapshotSessionManager | None
) -> bool:
    """Memory on, and the user's own message asks for it (ADR-0024). Never on a decision."""
    return session_manager is not None and bool(request.preference_fields)


def run_tool_names(
    request: FleetRequest,
    session_manager: SnapshotSessionManager | None,
    mcp_tools: Sequence[AgentTool],
) -> frozenset[str]:
    """The tools this run's agent is given and allowed (the same rule as `run_fleet_agent`)."""
    return allowed_tool_names(
        mcp_tools,
        propose=can_propose(request, session_manager),
        preferences=can_set_preferences(request, session_manager),
    )


async def run_fleet_agent(
    model: Model,
    *,
    message: str,
    history: Sequence[tuple[HistoryRole, str]],
    request: FleetRequest,
    deadline_s: float,
    session_manager: SnapshotSessionManager | None = None,
    mcp_tools: Sequence[AgentTool] = (),
    on_event: StreamEventHandler | None = None,
    cancel_signal: threading.Event | None = None,
) -> AgentAnswer:
    """Answer one question. Raises the backend failure a tool recorded, or a deadline error.

    With a `session_manager` (the memory is on), `history` is ignored: the conversation comes
    from the user's remembered snapshot instead. `on_event` and `cancel_signal`: the streaming
    route's (see the module header); None on the JSON route."""
    run = functools.partial(_run, on_event=on_event, cancel_signal=cancel_signal)
    if session_manager is None:
        agent = build_fleet_agent(model, history_to_messages(history), mcp_tools=mcp_tools)
    else:
        agent = await build_remembering_agent(
            model,
            session_manager,
            mcp_tools,
            propose=can_propose(request, session_manager),
            preferences=can_set_preferences(request, session_manager),
        )
        pending = pending_approvals(agent)
        if pending:
            raise ApprovalPendingError(pending[0])
    return await run(agent, message, request, deadline_s, language_of=message)


async def resume_fleet_agent(
    model: Model,
    *,
    interrupt_id: str,
    approve: bool,
    request: FleetRequest,
    deadline_s: float,
    session_manager: SnapshotSessionManager,
    mcp_tools: Sequence[AgentTool] = (),
) -> AgentAnswer:
    """Resume the user's pending proposal with a human decision (docs "Interrupts").

    The response is built HERE, from the API's validated decision: it is never model output."""
    # The tool is given whatever the role: a user who can no longer approve must still be able to
    # reject. It takes one proposal per run, the resumed one, so the model cannot add another. One
    # rare exception, where nothing can be written: ADR-0020, "What remains".
    agent = await build_remembering_agent(model, session_manager, mcp_tools, propose=True)
    pending = [interrupt for interrupt in pending_approvals(agent) if interrupt.id == interrupt_id]
    if not pending:
        raise UnknownApprovalError()
    # The docs' resume shape. The response is a fixed string chosen here from the API's
    # validated decision: never text from the model or the client.
    responses: list[InterruptResponseContent] = []
    for interrupt in pending:
        responses.append(
            {
                "interruptResponse": {
                    "interruptId": interrupt.id,
                    "response": APPROVE if approve else REJECT,
                }
            }
        )
    before = agent.take_snapshot(preset="session")  # a deep copy: the run cannot change it
    try:
        return await _run(
            agent, responses, request, deadline_s, language_of=str(pending[0].reason["summary"])
        )
    except BaseException:  # also `CancelledError`, the API's hard timeout
        if request.decision is None:
            await _restore_memory(agent, session_manager, before)
        raise
    finally:
        if request.decision is not None and pending_approvals(agent):
            # Cancelled after the tool applied the decision: Strands kept the interrupt open
            # (ARCHITECTURE.md 4.6). The decision is done and reported; start the memory afresh.
            _log.warning("decided proposal left open by a cancelled run: conversation reset")
            await session_manager.delete_session()


async def _restore_memory(
    agent: Agent, session_manager: SnapshotSessionManager, before: Snapshot
) -> None:
    """Put the user's memory back as it was before a decision that was not applied.

    Strands has already saved the failed run, with the tool's error as its result: the next
    decision would replay that error instead of running the tool (ARCHITECTURE.md 4.6). Never
    raises: the error that ended the run must reach the API."""
    try:
        agent.load_snapshot(before)
        await session_manager.save_snapshot(agent, is_latest=True)
    except Exception as error:
        _log.warning(
            "memory not restored after a failed decision",
            extra={"fields": {"error_class": type(error).__name__}},
        )


async def _run(
    agent: Agent,
    prompt: AgentInput,
    request: FleetRequest,
    deadline_s: float,
    *,
    language_of: str,
    on_event: StreamEventHandler | None = None,
    cancel_signal: threading.Event | None = None,
) -> AgentAnswer:
    """Run the agent within the deadline and turn its result into an `AgentAnswer`."""
    result, expired = await _invoke(agent, prompt, request, deadline_s, on_event, cancel_signal)
    if request.failure is not None:
        raise request.failure
    if result.stop_reason == "cancelled" and expired:
        raise AgentDeadlineExceededError()
    return answer_from_result(result, request.tools_used, language_of)


async def _invoke(
    agent: Agent,
    prompt: AgentInput,
    request: FleetRequest,
    deadline_s: float,
    on_event: StreamEventHandler | None,
    cancel_signal: threading.Event | None,
) -> tuple[AgentResult, bool]:
    """The `stream_async` loop within the deadline: the result, and whether the time ran out."""
    with Deadline(deadline_s, cancel_signal) as deadline:
        # What `invoke_async` does inside (module header), plus the optional `on_event`.
        # strands 1.70.0 annotates `stream_async` as `AsyncIterator[Any]`, but it is an `async def`
        # generator (`strands/agent/agent.py`), so it can be closed. `aclosing` closes it HERE if
        # the loop stops early (an exception from `on_event`): Strands' own `finally` blocks (the
        # snapshot save on `AfterInvocationEvent`) then run before the caller releases the user's
        # lock, not later from the async-generator finalizer.
        stream = agent.stream_async(
            prompt,
            invocation_state={INVOCATION_STATE_KEY: request},
            limits=request_limits(),
            cancel_signal=deadline.signal,
        )
        event: Mapping[str, Any] = {}
        try:
            async with contextlib.aclosing(cast(AsyncGenerator[Any, None], stream)) as events:
                async for event in events:
                    if on_event is not None:
                        on_event(event)
            result: AgentResult = event["result"]
        except MaxTokensReachedException:
            # Strands raises for this limit only; the others come back as a stop reason. Same end
            # for all: a result without a `FleetAnswer`. The history is already saved and valid
            # (ARCHITECTURE.md, section 1, step 7).
            result = AgentResult(
                "max_tokens", agent.messages[-1], agent.event_loop_metrics, state={}
            )
    return result, deadline.expired

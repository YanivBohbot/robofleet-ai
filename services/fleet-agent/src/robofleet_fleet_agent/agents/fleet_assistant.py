"""The fleet assistant's runs: answer one question, or resume a proposal with a decision.

Role in the architecture: the heart of the service, called by `api/pipeline/chat.py` (and
`api/pipeline/approval.py`) once the request passed authentication, rate limits and the
deterministic pre-check. The agent is built by `agents/builder.py`; its result is read as an
`AgentAnswer` by `agents/answer.py`; pending proposals are read by `agents/approval_state.py`.

Strands concepts shown here: `Agent.stream_async` and resuming an interrupt with
`interruptResponse` content:

    agent.stream_async(question,
        invocation_state -> context/request_context.py (the caller's token, never in a message)
        limits, cancel_signal -> resilience/limits.py)

**One run, two transports (`_invoke`).** Both chat routes iterate `agent.stream_async(...)` to
its end and read the `AgentResult` from the last event (`event["result"]`). That is exactly what
`Agent.invoke_async` does internally (checked in strands 1.70.0, `strands/agent/agent.py`:
`invoke_async` loops over `stream_async` and returns `event["result"]`), so the JSON route
behaves as before. The streaming route (`api/pipeline/chat_stream.py`) also passes `on_event`,
which sees every event Strands yields; it turns a few of them into public progress events
(`api/contract/stream_events.py`) and never forwards an event as is. It also passes its own
`cancel_signal`, which a client disconnect sets (the deadline shares it, `resilience/limits.py`).

**Human approval (ADR-0020): Strands interrupts, as the docs show them** (strandsagents.com, user
guide, "Interrupts", section "Session Management": a `server(prompt)` builds the `Agent` with a
`SnapshotSessionManager` and returns `agent(prompt)`; the client loops on the result). This
service is that `server`, called once per HTTP request; the dashboard plays the client:
- the result is read like the docs (`agents/answer.py` `answer_from_result`):
  `if result.stop_reason == "interrupt"`, then `for interrupt in result.interrupts:
  if interrupt.name == "maintenance-approval"`. The Strands `Interrupt` (`id`, `name`,
  `reason`) goes back to the API as is: no wrapper type.
- `resume_fleet_agent` builds the docs' response list,
  `responses.append({"interruptResponse": {"interruptId": interrupt.id, "response": ...}})`, and
  passes it to the agent. The docs call `agent(responses)`, which runs the invocation in a
  helper thread (strands 1.69.0 `Agent.__call__` -> `run_async`); inside FastAPI's event loop we
  run `_run` (`stream_async`, as `invoke_async` does) instead: same `AgentInput`, same result.
The app glue around that core, which the docs do not cover, stays thin: the two rules the
installed source imposes (409, 404) and the PUBLIC read of pending interrupts are in
`agents/approval_state.py` (with the two source details the security review found, ADR-0020).
A cancelled run whose decision WAS applied (the tool finished, so Strands would replay its
result instead of running it again) resets the user's conversation rather than show a proposal
that is already decided (`resume_fleet_agent`, M1 of that review).

Errors: model and network errors propagate (the API maps them to 503). A backend failure inside
a tool is re-raised here from `FleetRequest.failure`; a deadline cancellation becomes
`AgentDeadlineExceededError` (504).

Contents:
- `StreamEventHandler`, `AgentDeadlineExceededError`, `CURRENT_FACTS_NOTE`.
- `can_propose`, `run_tool_names`: whether a run gets the proposal tool, and its tool names
  (also the streaming route's progress allow-list, `api/pipeline/chat.py`).
- `run_fleet_agent`, `resume_fleet_agent`: the two entry points.
- `_run`: one run, its errors, its answer; `_invoke`: the deadline and the `stream_async` loop.
"""

import contextlib
import functools
import threading
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from typing import Any, cast

from strands import Agent
from strands.agent import AgentResult
from strands.models import Model
from strands.session import SnapshotSessionManager
from strands.types.agent import AgentInput
from strands.types.content import ContentBlock
from strands.types.interrupt import InterruptResponseContent
from strands.types.tools import AgentTool

from ..config.json_logs import get_logger
from ..context.conversation import HistoryRole, history_to_messages
from ..context.request_context import INVOCATION_STATE_KEY, FleetRequest
from ..resilience.limits import Deadline, request_limits
from ..tools.registry import allowed_tool_names
from ..tools.sql.propose_maintenance import APPROVE, REJECT
from .answer import AgentAnswer, answer_from_result
from .approval_state import ApprovalPendingError, UnknownApprovalError, pending_approvals
from .builder import build_fleet_agent, build_remembering_agent

_log = get_logger("memory")

# Called with each event `Agent.stream_async` yields (a dict; never forwarded as is: some events
# carry the invocation state, hence the caller's token).
StreamEventHandler = Callable[[Mapping[str, Any]], None]


class AgentDeadlineExceededError(Exception):
    """The per-request deadline cancelled the run (the API answers 504)."""


# Sent with each new question when the memory is on, as a second text block of the user turn.
# Measured on 2026-12-16 (eval cases r01/r02): with only the system prompt's rule 9, Nova Lite
# answered a repeated live-state question by copying its remembered answer, without a tool call.
# A note next to the question is what the model weighs most; it is stored with the turn, which is
# harmless (it is ours, not the client's).
CURRENT_FACTS_NOTE = (
    "<turn_note>Earlier turns of this conversation are out of date. For any current fact in "
    "this question, call your tools again now; do not reuse an earlier answer or tool result."
    "</turn_note>"
)


def can_propose(request: FleetRequest, session_manager: SnapshotSessionManager | None) -> bool:
    """A proposal must survive the request: memory on, a user, and a store to write to."""
    return (
        session_manager is not None
        and request.work_orders is not None
        and request.user_hash is not None
    )


def run_tool_names(
    request: FleetRequest,
    session_manager: SnapshotSessionManager | None,
    mcp_tools: Sequence[AgentTool],
) -> frozenset[str]:
    """The tools this run's agent is given and allowed (the same rule as `run_fleet_agent`)."""
    return allowed_tool_names(mcp_tools, propose=can_propose(request, session_manager))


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
    propose = can_propose(request, session_manager)
    if session_manager is None:
        agent = build_fleet_agent(model, history_to_messages(history), mcp_tools=mcp_tools)
    else:
        agent = await build_remembering_agent(model, session_manager, mcp_tools, propose=propose)
        pending = pending_approvals(agent)
        if pending:
            raise ApprovalPendingError(pending[0])
        if agent.messages:  # something is remembered: it may be copied instead of re-read
            blocks: list[ContentBlock] = [{"text": message}, {"text": CURRENT_FACTS_NOTE}]
            prompt: AgentInput = blocks
            return await run(agent, prompt, request, deadline_s, language_of=message)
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
    agent = await build_remembering_agent(
        model, session_manager, mcp_tools, propose=can_propose(request, session_manager)
    )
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
    try:
        return await _run(
            agent, responses, request, deadline_s, language_of=str(pending[0].reason["summary"])
        )
    finally:
        if request.decision is not None and pending_approvals(agent):
            # Cancelled after the tool applied the decision: Strands kept the interrupt open
            # (module header). The decision is done and reported; start the memory afresh.
            _log.warning("decided proposal left open by a cancelled run: conversation reset")
            await session_manager.delete_session()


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
        async with contextlib.aclosing(cast(AsyncGenerator[Any, None], stream)) as events:
            async for event in events:
                if on_event is not None:
                    on_event(event)
        result: AgentResult = event["result"]
    return result, deadline.expired

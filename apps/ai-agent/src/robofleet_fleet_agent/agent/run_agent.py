"""Runs the agent: `run_fleet_agent` answers a question.

The agent comes from `build_agent.py`; its result is read by `structured_output/agent_answer.py`.
`run_within_deadline` does the run itself. `approval/resume_agent.py` also uses it, to continue
after a human's decision.

Strands concept: `agent.stream_async(...)` gives the events of the run, and the last one holds the
result. The caller's token travels in `invocation_state`, never in a message.

- A failure of the backend in a tool is raised again here (401 or 503); the deadline gives
  `AgentDeadlineExceededError` (504).
"""

import contextlib
import threading
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from typing import Any, cast

from strands import Agent
from strands.agent import AgentResult
from strands.models import Model
from strands.session import SnapshotSessionManager
from strands.types.agent import AgentInput
from strands.types.exceptions import MaxTokensReachedException
from strands.types.tools import AgentTool

from .approval.pending_proposals import ApprovalPendingError, pending_approvals
from .build_agent import build_remembering_agent
from .fleet_request import INVOCATION_STATE_KEY, FleetRequest
from .limits import Deadline, request_limits
from .structured_output.agent_answer import AgentAnswer, answer_from_result
from .tools.maintenance.propose_maintenance import APPROVER_ROLES
from .tools.tool_list import allowed_tool_names

# Called with each event `Agent.stream_async` yields (a dict; never forwarded as is: some events
# carry the invocation state, hence the caller's token).
StreamEventHandler = Callable[[Mapping[str, Any]], None]


class AgentDeadlineExceededError(Exception):
    """The per-request deadline cancelled the run (the API answers 504)."""


def can_propose(request: FleetRequest) -> bool:
    """The user can approve it, and there is a store to write it to."""
    return request.role in APPROVER_ROLES and request.work_orders is not None


def can_set_preferences(request: FleetRequest) -> bool:
    """The user's own message asks for it (ADR-0024). Never on a decision."""
    return bool(request.preference_fields)


def run_tool_names(request: FleetRequest, mcp_tools: Sequence[AgentTool]) -> frozenset[str]:
    """The tools this run's agent is given and allowed (the same rule as `run_fleet_agent`)."""
    return allowed_tool_names(
        mcp_tools, propose=can_propose(request), preferences=can_set_preferences(request)
    )


async def run_fleet_agent(
    model: Model,
    *,
    message: str,
    request: FleetRequest,
    deadline_s: float,
    session_manager: SnapshotSessionManager,
    mcp_tools: Sequence[AgentTool] = (),
    on_event: StreamEventHandler | None = None,
    cancel_signal: threading.Event | None = None,
) -> AgentAnswer:
    """Answer one question. Raises the backend failure a tool recorded, or a deadline error.

    `on_event` and `cancel_signal`: the streaming route's (see the module header); None on the
    JSON route."""
    agent = await build_remembering_agent(
        model,
        session_manager,
        mcp_tools,
        propose=can_propose(request),
        preferences=can_set_preferences(request),
    )
    pending = pending_approvals(agent)
    if pending:
        raise ApprovalPendingError(pending[0])
    return await run_within_deadline(
        agent,
        message,
        request,
        deadline_s,
        language_of=message,
        on_event=on_event,
        cancel_signal=cancel_signal,
    )


async def run_within_deadline(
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
            # for all: a result without a `FleetAnswer`. The history is already saved and valid.
            result = AgentResult(
                "max_tokens", agent.messages[-1], agent.event_loop_metrics, state={}
            )
    if request.failure is not None:
        raise request.failure
    if result.stop_reason == "cancelled" and deadline.expired:
        raise AgentDeadlineExceededError()
    return answer_from_result(result, request, language_of)

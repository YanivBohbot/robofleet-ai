"""Continues a run that stopped on a maintenance proposal, with the human's decision.

`resume_fleet_agent` finds the waiting proposal in the user's memory, gives Strands the decision,
and lets `run_within_deadline` (`agent/run_agent.py`) do the rest, as for a question.

Strands concept: after an interrupt, the agent is called again with an `interruptResponse` instead
of a text. Strands runs the tool again from its first line, and `interrupt()` returns the decision.

- A decision that fails before it is applied is undone in the memory, so the user can decide again.
- A decision that was applied is never undone. Details: docs/approval.md.
"""

from collections.abc import Sequence

from strands import Agent, Snapshot
from strands.models import Model
from strands.session import SnapshotSessionManager
from strands.types.interrupt import InterruptResponseContent
from strands.types.tools import AgentTool

from ...config.json_logs import get_logger
from ..build_agent import build_remembering_agent
from ..fleet_request import FleetRequest
from ..run_agent import run_within_deadline
from ..structured_output.agent_answer import AgentAnswer
from ..tools.maintenance.propose_maintenance import APPROVE, REJECT
from .pending_proposals import UnknownApprovalError, pending_approvals

_log = get_logger("memory")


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
        return await run_within_deadline(
            agent, responses, request, deadline_s, language_of=str(pending[0].reason["summary"])
        )
    except BaseException:  # also `CancelledError`, the API's hard timeout
        if request.decision is None:
            await _restore_memory(agent, session_manager, before)
        raise
    finally:
        if request.decision is not None and pending_approvals(agent):
            # Cancelled after the tool applied the decision: Strands kept the interrupt open
            # (docs/approval.md). The decision is done and reported; start the memory afresh.
            _log.warning("decided proposal left open by a cancelled run: conversation reset")
            await session_manager.delete_session()


async def _restore_memory(
    agent: Agent, session_manager: SnapshotSessionManager, before: Snapshot
) -> None:
    """Put the user's memory back as it was before a decision that was not applied.

    Strands has already saved the failed run, with the tool's error as its result: the next
    decision would replay that error instead of running the tool (docs/approval.md). Never
    raises: the error that ended the run must reach the API."""
    try:
        agent.load_snapshot(before)
        await session_manager.save_snapshot(agent, is_latest=True)
    except Exception as error:
        _log.warning(
            "memory not restored after a failed decision",
            extra={"fields": {"error_class": type(error).__name__}},
        )

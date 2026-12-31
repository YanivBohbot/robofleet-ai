"""Is a proposal waiting for this user's decision?

`agent/run_agent.py` asks before it sends anything: a question then gets 409, and a decision that
names no waiting proposal 404. Strands itself would raise `TypeError` or `KeyError`.

Strands concept: a saved conversation also holds the interrupts not yet answered. They are read with
the public `Agent.take_snapshot`, never with the private `agent._interrupt_state`.
"""

from typing import Any

from strands import Agent
from strands.interrupt import Interrupt

from ..tools.maintenance.propose_maintenance import APPROVAL_INTERRUPT, is_proposal_reason


class ApprovalPendingError(Exception):
    """A chat message arrived while a maintenance proposal waits for a decision (409)."""

    def __init__(self, pending: Interrupt) -> None:
        super().__init__("a maintenance proposal is pending")
        self.pending = pending


class UnknownApprovalError(Exception):
    """No pending proposal of this user has this interrupt id (404)."""


def _interrupt_state(agent: Agent) -> dict[str, Any]:
    state = agent.take_snapshot(preset="session").data.get("interrupt_state", {})
    return state if isinstance(state, dict) else {}


def pending_approvals(agent: Agent) -> list[Interrupt]:
    """The undecided maintenance proposals of a restored agent (public snapshot API).

    `response` is ignored on purpose: a cancelled resume leaves it set (docs/approval.md)."""
    state = _interrupt_state(agent)
    if not state.get("activated"):
        return []
    interrupts = [Interrupt(**data) for data in state.get("interrupts", {}).values()]
    return [i for i in interrupts if i.name == APPROVAL_INTERRUPT]


def interrupt_state_ok(agent: Agent) -> bool:
    """False when Strands would refuse every chat: activated, without a well-formed proposal."""
    if not _interrupt_state(agent).get("activated"):
        return True
    try:
        pending = pending_approvals(agent)
    except (TypeError, ValueError, AttributeError):  # `Interrupt(**data)` on a tampered file
        return False
    return bool(pending) and all(is_proposal_reason(i.reason) for i in pending)

"""The pending maintenance proposals of a restored agent, read through the public snapshot API.

Used by `agent/run_agent.py` before a chat message or a decision is sent to the agent: is a
proposal pending (a chat message then gets 409; a decision must name one, else 404), and is the
restored interrupt state usable at all (`agent/build_agent.py` resets it otherwise).

Strands concept: the interrupt state of a snapshot. It is read with the PUBLIC
`Agent.take_snapshot(preset="session")` and rebuilt as `Interrupt(**data)`, never through the
private `agent._interrupt_state` (strands 1.70.0, `strands/interrupt.py`,
`strands/types/_snapshot.py`).

- The 409 and 404 rules exist because Strands itself would raise `TypeError` / `KeyError`.
- A cancelled run leaves the state activated; why every approval interrupt then counts as
  pending: ARCHITECTURE.md 4.6 (ADR-0020 security review).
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

    `response` is ignored on purpose: a cancelled resume leaves it set (ARCHITECTURE.md 4.6)."""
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

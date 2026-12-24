"""The pending maintenance proposals of a restored agent, read through the public snapshot API.

Role in the architecture: a helper of `agents/fleet_assistant.py` (the runs) and
`agents/builder.py` (the restore) for the human approval of
ADR-0020. Before a chat message or a decision is sent to the agent, the fleet assistant asks
here whether a proposal is pending (a chat message then gets 409, a decision must name one of
them, else 404) and whether the restored interrupt state is usable at all.

The app glue around that core, which the docs do not cover, stays thin. The installed source
imposes two rules on it, so they are checked BEFORE invoking:
- while an interrupt is pending, a plain prompt raises `TypeError` (strands 1.69.0
  `interrupt.py` `_InterruptState.resume`, lines 138-147): a chat message raises
  `ApprovalPendingError` instead (the API answers 409);
- a response must name a pending interrupt, else `KeyError` (same function, lines 154-155): an
  unknown id, or another user's (their interrupts live in their own session), raises
  `UnknownApprovalError` (404).

Strands concept shown here: the interrupt state of a snapshot. Pending interrupts are read with
the PUBLIC `Agent.take_snapshot(preset="session")` (its `interrupt_state` is
`_InterruptState.to_dict()`) and rebuilt as `Interrupt(**data)`, the way the source's
`_InterruptState.from_dict` does; never through the private `agent._interrupt_state` (checked in
strands 1.69.0 and again in 1.70.0, `strands/interrupt.py`, `strands/types/_snapshot.py`).

Two source details the docs do not mention, found by the security review (ADR-0020):
- a run CANCELLED by the deadline skips `end_tool_cycle` (strands 1.69.0 `event_loop.py`
  1166-1171, unchanged in 1.70.0): the interrupt state stays activated, with the response the
  resume set. So every approval interrupt of an activated state counts as pending, whatever its
  `response`: the next decision overwrites it (`_InterruptState.resume`), `may_approve` still
  gates the write, and `ON CONFLICT DO NOTHING` makes a second approval a no-op;
- a restored state that is activated but holds no well-formed proposal (a tampered file, or a
  shape this code no longer writes) would make every chat raise `TypeError`: `interrupt_state_ok`
  reports it, and the fleet assistant resets it like an unreadable snapshot.

Contents:
- `ApprovalPendingError` (409), `UnknownApprovalError` (404): the two rules above.
- `pending_approvals`: the undecided maintenance proposals of a restored agent.
- `interrupt_state_ok`: False when Strands would refuse every chat (see above).
"""

from typing import Any

from strands import Agent
from strands.interrupt import Interrupt

from ..tools.sql.propose_maintenance import APPROVAL_INTERRUPT, is_proposal_reason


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

    `response` is ignored on purpose: a cancelled resume leaves it set (see the module header)."""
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

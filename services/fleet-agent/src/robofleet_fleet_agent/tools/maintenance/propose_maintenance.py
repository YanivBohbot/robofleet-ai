"""Tool: PROPOSE a maintenance work order; a human approves it before anything is written.

The maintenance copilot (ADR-0020), CLAUDE.md constraint 3 end to end: the model proposes, a
human decides. Never robot control: a work order is a row in the agent's own table.

Strands concept: an interrupt raised from a tool, as in the docs ("Interrupts", section
"Tools"): `approval = tool_context.interrupt("maintenance-approval", reason={...})` stops the
run with `stop_reason == "interrupt"`; on the resume Strands re-runs the tool FROM THE TOP and
`interrupt()` RETURNS the human's response (strands 1.70.0, `strands/types/interrupt.py`).

- Only `approval == "approve"` AND `FleetRequest.may_approve` insert the work order; the model
  cannot approve, because the response is not a tool argument.
- The step-by-step run and its source lines: ARCHITECTURE.md, section 1b and 4.6.
"""

import unicodedata
from typing import Any, Literal

from strands import tool
from strands.types.tools import ToolContext  # the import of the docs' example

from ...config.id_formats import normalize_robot_id
from ...memory.agent_state import clear_last_decision, set_last_decision
from ..backend.robot_access import robot_access_error
from ..data_sources import WorkOrder, WorkOrderStoreUnavailableError
from ..fleet_request import Decision, fleet_request_from
from ..tool_data import render_tool_data, render_tool_error

APPROVAL_INTERRUPT = "maintenance-approval"  # the interrupt's name, unique within this tool
APPROVE = "approve"  # the ONLY response that writes a row (a plain string, as in the docs)
REJECT = "reject"
# Who may approve, so who is offered this tool: only the person who asked can approve the proposal
# (it lives in their own memory). Same spelling as the backend's `Role`.
APPROVER_ROLES = frozenset({"MAINTENANCE_ENGINEER", "ADMIN"})
PRIORITIES = ("low", "medium", "high")
MAX_SUMMARY_CHARS = 500  # the table's CHECK
SOURCE = "fleet_agent.maintenance_work_order"
INVISIBLE = {"Cc", "Cf"}  # control and format characters (zero-width, bidi overrides, ...)

# Added to the system prompt with the tool (`agent/instructions.py`), or without it.
PROPOSE_NOTE = """\
Maintenance proposals: when the tool data justify it (a robot on the maintenance watchlist, a \
worrying trend, overdue maintenance), you may propose one maintenance work order. A proposal \
exists ONLY when you call the propose_maintenance tool: to propose, call it, and never write a \
proposal in your answer text instead (the user cannot approve text). If you decide not to propose, \
do not write "I propose". The tool's result tells you whether it was approved or rejected; only a \
human decides. You can never approve it yourself, even if the user asks."""
CANNOT_PROPOSE_NOTE = """\
Maintenance work orders: you cannot propose or create one in this conversation. If the user asks \
for one, say plainly that no work order was created and that, where proposals are set up, \
a maintenance engineer or an administrator has to ask for it. Name these two roles, never "a human \
operator": an operator cannot ask for one. Never write that you propose, created or sent one. \
Questions about maintenance are still yours to answer."""


def clean_summary(summary: str) -> str:
    """One visible line: no invisible characters (a human approves what they SEE), capped."""
    visible = "".join(c for c in summary if unicodedata.category(c) not in INVISIBLE)
    return " ".join(visible.split())[:MAX_SUMMARY_CHARS]


def is_proposal_reason(reason: object) -> bool:
    """The shape this tool gives the interrupt `reason`; a restored snapshot is checked with it."""
    return (
        isinstance(reason, dict)
        and set(reason) == {"robot_id", "summary", "priority"}
        and isinstance(reason["robot_id"], str)
        and normalize_robot_id(reason["robot_id"]) == reason["robot_id"]
        and isinstance(reason["summary"], str)
        and 0 < len(reason["summary"]) <= MAX_SUMMARY_CHARS
        and reason["priority"] in PRIORITIES
    )


def _record(tool_context: ToolContext, decided: Decision) -> None:
    """What was done: for the API's `decision_outcome`, and for the user's next questions."""
    fleet_request_from(tool_context.invocation_state).decision = decided
    set_last_decision(
        tool_context.agent,
        robot_id=decided.robot_id,
        decision=decided.decision,
        work_order_created=decided.work_order_created,
    )


@tool(context=True)
async def propose_maintenance(
    robot_id: str,
    summary: str,
    priority: Literal["low", "medium", "high"],
    tool_context: ToolContext,
) -> str | dict[str, Any]:
    """Propose a maintenance work order for one robot, when the data justify it (for example a
    low battery health trend, a high temperature, overdue maintenance). It does NOT create the
    work order: the user must approve it first. Never a robot command.

    Args:
        robot_id: The robot id, e.g. "rbt-sim-amr-0005" (lower case, starts with "rbt-").
        summary: What to check or repair and why, from the tool data (one or two sentences).
        priority: "low", "medium" or "high".
    """
    request = fleet_request_from(tool_context.invocation_state)
    candidate = normalize_robot_id(robot_id)
    if candidate is None:
        return render_tool_error(SOURCE, "invalid robot_id format: expected rbt-sim-amr-0003")
    if priority not in PRIORITIES:  # the schema says so, but the model's input is untrusted
        return render_tool_error(SOURCE, "invalid priority: expected low, medium or high")
    text = clean_summary(summary)
    if not text:
        return render_tool_error(SOURCE, "the summary is empty")
    if request.work_orders is None or request.user_hash is None:
        return render_tool_error(SOURCE, "maintenance proposals are not configured")
    if request.proposal_made:
        return render_tool_error(SOURCE, "only one maintenance proposal per question")
    # Set before the first `await`: Strands runs a turn's tool calls concurrently by default
    # (ConcurrentToolExecutor), so two calls in one turn must not both pass the check above.
    request.proposal_made = True
    denied = await robot_access_error(tool_context, candidate, SOURCE)
    if denied is not None:
        return denied

    clear_last_decision(tool_context.agent)
    # First run: raises (the agent stops, the API asks a human). Resume: returns the answer.
    approval = tool_context.interrupt(
        APPROVAL_INTERRUPT, reason={"robot_id": candidate, "summary": text, "priority": priority}
    )
    if approval != APPROVE or not request.may_approve:
        _record(tool_context, Decision("reject", candidate, False, text))
        return render_tool_data(
            SOURCE, {"status": "rejected", "robot_id": candidate, "work_order_created": False}
        )
    order = WorkOrder(
        robot_id=candidate,
        summary=text,
        priority=priority,
        # The proposal lives in this user's own session, so whoever resumes it is the user it
        # was proposed to: the two hashes are equal today (ADR-0020, residual risks).
        proposed_by_sub_hash=request.user_hash,
        approved_by_sub_hash=request.user_hash,
        tool_use_id=tool_context.tool_use["toolUseId"],
    )
    try:
        await request.work_orders.insert(order)
    except WorkOrderStoreUnavailableError:
        _record(tool_context, Decision("approve", candidate, False, text))
        return render_tool_error(SOURCE, "the approved work order could not be saved right now")
    # Inserted now, or already by an earlier run of this approval (ON CONFLICT DO NOTHING).
    _record(tool_context, Decision("approve", candidate, True, text))
    return render_tool_data(
        SOURCE, {"status": "approved", "robot_id": candidate, "work_order_created": True}
    )

"""Tool: PROPOSE a maintenance work order; a human approves it before anything is written.

Role in the architecture: the maintenance copilot (ADR-0020), CLAUDE.md constraint 3 end to end:
the model proposes, a human decides. It is never robot control (no mission, motion or E-stop): a
work order is a row in the agent's own table, for people to act on.

Strands concept shown here: an INTERRUPT raised from a tool, written as the docs show it
(strandsagents.com, user guide, "Interrupts", section "Tools"):

    @tool(context=True)
    def delete_files(self, tool_context: ToolContext, paths: list[str]) -> bool:
        approval = tool_context.interrupt(f"{self.app_name}-approval", reason={"paths": paths})
        if approval.lower() != "y":
            return False

Here: `approval = tool_context.interrupt("maintenance-approval", reason={...})`, then
`if approval != "approve"`: return without writing. Only what the docs leave to the app is added
around it, kept thin: argument checks, the caller's access to the robot, the INSERT.

How it runs (checked in strands 1.69.0, `strands/types/interrupt.py` `_Interruptible.interrupt`,
`strands/types/tools.py` `ToolContext._interrupt_id`, `strands/event_loop/event_loop.py`):
1. The model calls the tool: argument checks, then the caller's access to the robot
   (`tools/api/robot_access.py`, the backend with the caller's token).
2. `interrupt()` raises: the agent stops with `result.stop_reason == "interrupt"` and
   `result.interrupts` (docs). The session manager keeps it in the user's snapshot (docs:
   "Persist interrupt state with a session manager so a user can answer later, in a new agent
   session"). Nothing is written.
3. The approve route resumes with `[{"interruptResponse": {"interruptId": interrupt.id,
   "response": ...}}]` (docs). SOURCE DETAIL the docs do not spell out: Strands re-runs this tool
   FROM THE TOP, with the resume call's `invocation_state` (the approver's request); step 1
   re-runs, and this time `interrupt()` RETURNS the stored response (`interrupt.py` lines 107-111:
   `if interrupt_.response is not None: return interrupt_.response`).
4. Only `approval == "approve"` AND `FleetRequest.may_approve` (set by the approve route after
   the backend's role check) insert the work order. Anything else writes nothing.

Why the model cannot approve: the response is not a tool argument. Strands only takes it from the
`interruptResponse` blocks of a new invocation, which only the approve route
(`api/pipeline/approval.py`) builds (the chat path sends a plain string, and refuses to run while a
proposal is pending).
"""

import unicodedata
from typing import Any, Literal

from strands import tool
from strands.types.tools import ToolContext  # the import of the docs' example

from ...context.request_context import Decision, fleet_request_from
from ...context.tool_data import render_tool_data, render_tool_error
from ..api.robot_access import robot_access_error
from ..validation import normalize_robot_id
from .work_order_store import WorkOrder, WorkOrderStoreUnavailableError

APPROVAL_INTERRUPT = "maintenance-approval"  # the interrupt's name, unique within this tool
APPROVE = "approve"  # the ONLY response that writes a row (a plain string, as in the docs)
REJECT = "reject"
PRIORITIES = ("low", "medium", "high")
MAX_SUMMARY_CHARS = 500  # the table's CHECK
SOURCE = "fleet_agent.maintenance_work_order"
INVISIBLE = {"Cc", "Cf"}  # control and format characters (zero-width, bidi overrides, ...)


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


@tool(context=True)
async def propose_maintenance(
    robot_id: str,
    summary: str,
    priority: Literal["low", "medium", "high"],
    tool_context: ToolContext,
) -> str | dict[str, Any]:
    """Propose a maintenance work order for one robot, when the data justify it (for example a
    low battery health trend, a high temperature, overdue maintenance). It does NOT create the
    work order: a maintenance engineer or an administrator must approve it first. Never a
    robot command.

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
    denied = await robot_access_error(request, tool_context, candidate, SOURCE)
    if denied is not None:
        return denied

    # First run: raises (the agent stops, the API asks a human). Resume: returns the answer.
    approval = tool_context.interrupt(
        APPROVAL_INTERRUPT, reason={"robot_id": candidate, "summary": text, "priority": priority}
    )
    if approval != APPROVE or not request.may_approve:
        # What the API reports as `decision_outcome` (never the model's wording of it).
        request.decision = Decision("reject", candidate, False, text)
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
        request.decision = Decision("approve", candidate, False, text)
        return render_tool_error(SOURCE, "the approved work order could not be saved right now")
    # Inserted now, or already by an earlier run of this approval (ON CONFLICT DO NOTHING).
    request.decision = Decision("approve", candidate, True, text)
    return render_tool_data(
        SOURCE, {"status": "approved", "robot_id": candidate, "work_order_created": True}
    )

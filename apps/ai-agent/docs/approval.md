# A proposal and its approval

How a run stops in the middle of a tool, waits for a human, and goes on in another request. The files: `agent/tools/maintenance/propose_maintenance.py` (the tool), `agent/approval/resume_agent.py` (`resume_fleet_agent`), `api/routes/approve_or_reject.py` (the route), `agent/approval/pending_proposals.py` (is a proposal waiting?). What the dashboard sends and receives: [README](../README.md#a-maintenance-proposal).

## The two requests

```
1.  POST /chat   "Robot 5 runs hot, what should we do?"
      the model calls propose_maintenance(robot_id, summary, priority)
        the tool checks the arguments, then that this user may see the robot
        approval = tool_context.interrupt("maintenance-approval", reason={...})   <- stops here
      Strands saves the user's memory, with the waiting proposal
    200  {..., "needs_approval": {"interrupt_id", "robot_id", "summary", "priority"}}

2.  POST /chat/approve   {"interrupt_id": "...", "decision": "approve"}
      the backend says the user's role NOW: maintenance engineer or administrator, else 403
      the proposal must wait in THIS user's memory, else 404
      agent.stream_async([{"interruptResponse": {"interruptId": ..., "response": "approve"}}])
        Strands runs the tool again, FROM ITS FIRST LINE
        interrupt(...) now returns "approve", and the tool writes the work order
      the model writes its last sentence
    200  {..., "decision_outcome": {"decision", "robot_id", "work_order_created"}}
```

What comes before `interrupt(...)` therefore runs twice, and must be safe to repeat.

## Why the model cannot approve

- The decision is not an argument of the tool. `resume_fleet_agent` builds it, from the choice the API has checked.
- The tool has a second lock, `FleetRequest.may_approve`. Only the approval route opens it, after the backend gave the role.
- The database account of the work orders may only insert, in one table.
- The user is shown `decision_outcome`, which the tool recorded, and not the model's sentence about it.

A run takes one proposal (`proposal_made`), even when the model calls the tool twice in one turn. A decision always gets the tool, whatever the role: a user who has lost the role must still be able to reject.

## When a decision fails

| How it ends | The proposal | The answer |
|---|---|---|
| an error **before** the decision was applied: backend, model, deadline | still waiting | the error; decide again |
| the backend says the user may not see this robot, or does not know it | gone | 200 without `decision_outcome` |
| an error or a limit **after** the decision was applied | decided | 200 with `decision_outcome` and a fixed text |
| the 30 s limit of the whole request | the caller cannot know | 504; send the **same** decision again |

**The first line needs an undo.** When the tool fails, Strands stores the error as its result and saves it. The next decision would read that error again instead of running the tool. So `resume_fleet_agent` takes a snapshot before the run, and puts it back after a failure (`_restore_memory`).

**The second line has none.** A rejection makes the same check, so the user could never get rid of the proposal.

**A decided proposal can stay open**, when the deadline cancels the run just after the tool has finished. The user's memory is then deleted: a proposal that is already decided must not be shown again. The work order exists, and the user was told.

An approval sent twice writes one row: `ON CONFLICT DO NOTHING`, on the user and the id of the tool call.

## Two rules that come from Strands

While a proposal waits, Strands refuses an ordinary message (`TypeError`) and an unknown id (`KeyError`). `pending_approvals` looks first, so the API can answer 409 or 404. It ignores the response stored in the proposal, because a cancelled run leaves one there although nothing was decided.

The cases that remain, and the security review: [ADR-0020](../../../docs/architecture/adr/0020-maintenance-proposals-human-approval.md).

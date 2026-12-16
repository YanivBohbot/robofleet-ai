"""The fleet assistant: assemble a Strands `Agent` for one question, run it, read its answer.

Role in the architecture: the heart of the service, called by `api/pipeline/chat.py` (and
`api/pipeline/approval.py`) once the request passed authentication, rate limits and the
deterministic pre-check. Everything the agent is made of is assembled here, so this file is the
map of the Strands concepts used:

    Agent(
        model                   -> models/bedrock.py (shared BedrockModel, Nova Lite)
        system_prompt           -> prompts/fleet_assistant.md (+ tools/mcp/mongodb.py's note)
        tools                   -> tools/registry.py (six read-only tools)
                                   + the MongoDB MCP tools listed at startup (tools/mcp/)
                                   + propose_maintenance when it can be resumed (ADR-0020)
        hooks                   -> hooks/tool_guard.py, hooks/audit_log.py,
                                   hooks/mcp_result_wrapper.py
        conversation_manager    -> context/conversation.py (SlidingWindowConversationManager)
        structured_output_model -> agents/answer.py (FleetAnswer)
        retry_strategy          -> resilience/retry.py
        session_manager         -> memory/conversation_memory.py (when the memory is on)
    ).invoke_async(question,
        invocation_state -> context/request_context.py (the caller's token, never in a message)
        limits, cancel_signal -> resilience/limits.py)

**A new Agent per request.** A Strands `Agent` keeps its own `messages` and refuses a second
concurrent call by default (`ConcurrencyException`, strands 1.69.0 `Agent.__init__`
`concurrent_invocation_mode`). Each question has its own history, so each one gets its own agent;
only the model (and its boto3 client) is shared. Building an agent is cheap (no network), except
with the memory on (below).

**Server-side memory (ADR-0019).** With a session manager, Strands restores the user's last
snapshot while the `Agent` is being built (`AgentInitializedEvent`, end of `Agent.__init__`). The
restore reads a file synchronously, so the agent is built in `asyncio.to_thread`. Then:
- the system prompt is set again from `prompts/`: a snapshot also stores the system prompt
  (`SnapshotSessionManager._capture`, `include=["system_prompt"]`), and `Agent.load_snapshot`
  would otherwise let the stored copy win over the code's;
- an unanswered question at the end is dropped: a run that failed (model error, deadline) is
  still saved (`AfterInvocationEvent` runs in a `finally`), and Bedrock refuses two user turns
  in a row for some models (strands `models/bedrock.py`, `_separate_tool_result_turns`).
What is re-sent is bounded by the conversation manager's window (`MEMORY_WINDOW_MESSAGES`,
applied before each save). The session manager saves the new snapshot after the run.

**No console output.** `callback_handler=None`: the default handler would print the model's text
and tool calls to stdout.

**Human approval (ADR-0020): Strands interrupts, as the docs show them** (strandsagents.com, user
guide, "Interrupts", section "Session Management": a `server(prompt)` builds the `Agent` with a
`SnapshotSessionManager` and returns `agent(prompt)`; the client loops on the result). This
service is that `server`, called once per HTTP request; the dashboard plays the client:
- `_run` reads the result like the docs: `if result.stop_reason == "interrupt"`, then
  `for interrupt in result.interrupts: if interrupt.name == "maintenance-approval"`. The Strands
  `Interrupt` (`id`, `name`, `reason`) goes back to the API as is: no wrapper type.
- `resume_fleet_agent` builds the docs' response list,
  `responses.append({"interruptResponse": {"interruptId": interrupt.id, "response": ...}})`, and
  passes it to the agent. The docs call `agent(responses)`, which runs the invocation in a
  helper thread (strands 1.69.0 `Agent.__call__` -> `run_async`); inside FastAPI's event loop we
  await `agent.invoke_async(responses)` instead: same `AgentInput`, same result.
The app glue around that core, which the docs do not cover, stays thin. The installed source
imposes two rules on it, so they are checked BEFORE invoking:
- while an interrupt is pending, a plain prompt raises `TypeError` (strands 1.69.0
  `interrupt.py` `_InterruptState.resume`, lines 138-147): a chat message raises
  `ApprovalPendingError` instead (the API answers 409);
- a response must name a pending interrupt, else `KeyError` (same function, lines 154-155): an
  unknown id, or another user's (their interrupts live in their own session), raises
  `UnknownApprovalError` (404).
Pending interrupts are read with the PUBLIC `Agent.take_snapshot(preset="session")` (its
`interrupt_state` is `_InterruptState.to_dict()`) and rebuilt as `Interrupt(**data)`, the way the
source's `_InterruptState.from_dict` does; never through the private `agent._interrupt_state`.

Two source details the docs do not mention, found by the security review (ADR-0020):
- a run CANCELLED by the deadline skips `end_tool_cycle` (strands 1.69.0 `event_loop.py`
  1166-1171): the interrupt state stays activated, with the response the resume set. So every
  approval interrupt of an activated state counts as pending, whatever its `response`: the next
  decision overwrites it (`_InterruptState.resume`), `may_approve` still gates the write, and
  `ON CONFLICT DO NOTHING` makes a second approval a no-op;
- a restored state that is activated but holds no well-formed proposal (a tampered file, or a
  shape this code no longer writes) would make every chat raise `TypeError`: it is reset like an
  unreadable snapshot (`_check_interrupt_state`). So is a cancelled run whose decision WAS applied
  (the tool finished, so Strands would replay its result instead of running it again): the
  user's conversation starts afresh rather than show a proposal that is already decided.

Errors: model and network errors propagate (the API maps them to 503). A backend failure inside
a tool is re-raised here from `FleetRequest.failure`.
"""

import asyncio
import functools
from collections.abc import Sequence
from typing import Any

from strands import Agent
from strands.interrupt import Interrupt
from strands.models import Model
from strands.session import SnapshotSessionManager
from strands.types.agent import AgentInput
from strands.types.content import ContentBlock, Messages
from strands.types.exceptions import SnapshotException
from strands.types.interrupt import InterruptResponseContent
from strands.types.tools import AgentTool

from ..config.json_logs import get_logger
from ..context.conversation import (
    MEMORY_WINDOW_MESSAGES,
    WINDOW_MESSAGES,
    HistoryRole,
    build_conversation_manager,
    history_to_messages,
)
from ..context.request_context import INVOCATION_STATE_KEY, FleetRequest
from ..guardrails.fixed_answers import (
    approval_needed_answer,
    incomplete_answer,
    refusal_answer,
)
from ..hooks.audit_log import AuditLog
from ..hooks.mcp_result_wrapper import McpResultWrapper
from ..hooks.tool_guard import ToolGuard
from ..prompts.loader import load_prompt
from ..resilience.limits import MAX_ANSWER_CHARS, Deadline, request_limits
from ..resilience.retry import model_retry_strategy
from ..tools.mcp.mongodb import PROMPT_NOTE as MCP_PROMPT_NOTE
from ..tools.registry import ALL_TOOLS, ALLOWED_TOOL_NAMES, PROPOSAL_TOOL
from ..tools.sql.propose_maintenance import (
    APPROVAL_INTERRUPT,
    APPROVE,
    REJECT,
    is_proposal_reason,
)
from .answer import ANSWER_TOOL_NAME, AgentAnswer, FleetAnswer

_log = get_logger("memory")

PROMPT_NAME = "fleet_assistant"
# A provider-side safety block (Bedrock guardrail or content filter) counts as a refusal.
PROVIDER_REFUSAL_STOP_REASONS = frozenset({"guardrail_intervened", "content_filtered"})


class AgentDeadlineExceededError(Exception):
    """The per-request deadline cancelled the run (the API answers 504)."""


class ApprovalPendingError(Exception):
    """A chat message arrived while a maintenance proposal waits for a decision (409)."""

    def __init__(self, pending: Interrupt) -> None:
        super().__init__("a maintenance proposal is pending")
        self.pending = pending


class UnknownApprovalError(Exception):
    """No pending proposal of this user has this interrupt id (404)."""


AGENT_ID = "fleet_assistant"  # part of the memory's storage keys: keep it stable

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


def system_prompt(mcp_tools: Sequence[AgentTool]) -> str:
    """The prompt file, plus the MongoDB note when its MCP tools are there."""
    prompt = load_prompt(PROMPT_NAME)
    return f"{prompt}\n\n{MCP_PROMPT_NOTE}" if mcp_tools else prompt


def build_fleet_agent(
    model: Model,
    history: Messages,
    *,
    mcp_tools: Sequence[AgentTool] = (),
    session_manager: SnapshotSessionManager | None = None,
    propose: bool = False,
) -> Agent:
    mcp_names = frozenset(tool.tool_name for tool in mcp_tools)
    proposal = [PROPOSAL_TOOL] if propose else []
    allowed = ALLOWED_TOOL_NAMES | mcp_names | {tool.tool_name for tool in proposal}
    return Agent(
        model=model,
        messages=history,
        tools=[*ALL_TOOLS, *proposal, *mcp_tools],
        system_prompt=system_prompt(mcp_tools),
        structured_output_model=FleetAnswer,
        callback_handler=None,
        conversation_manager=build_conversation_manager(
            WINDOW_MESSAGES if session_manager is None else MEMORY_WINDOW_MESSAGES
        ),
        hooks=[
            ToolGuard(allowed, ANSWER_TOOL_NAME),
            AuditLog(allowed, ANSWER_TOOL_NAME),
            McpResultWrapper(mcp_names),
        ],
        retry_strategy=model_retry_strategy(),
        name="fleet_assistant",
        agent_id=AGENT_ID,
        session_manager=session_manager,
    )


async def build_remembering_agent(
    model: Model,
    session_manager: SnapshotSessionManager,
    mcp_tools: Sequence[AgentTool] = (),
    *,
    propose: bool = False,
) -> Agent:
    """An agent restored from the user's memory, off the event loop (see the module header)."""
    build = functools.partial(
        build_fleet_agent,
        model,
        [],
        mcp_tools=mcp_tools,
        session_manager=session_manager,
        propose=propose,
    )
    try:
        agent = await asyncio.to_thread(build)
    except SnapshotException as error:
        # The stored snapshot is unreadable (an edited or truncated file, a schema Strands no
        # longer reads). Forget it and start this user's conversation afresh, instead of
        # failing every one of their requests until someone deletes the file by hand.
        _log.warning(
            "memory snapshot unreadable: conversation reset",
            extra={"fields": {"error_class": type(error).__name__}},
        )
        await session_manager.delete_session()
        agent = await asyncio.to_thread(build)
    if not _interrupt_state_ok(agent):
        _log.warning("memory snapshot has an unusable interrupt state: conversation reset")
        await session_manager.delete_session()
        agent = await asyncio.to_thread(build)
    agent.system_prompt = system_prompt(mcp_tools)
    while (
        agent.messages
        and agent.messages[-1]["role"] == "user"
        and not any("toolResult" in block for block in agent.messages[-1]["content"])
    ):
        agent.messages.pop()  # an unanswered question (see the module header)
    return agent


def _unique(names: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(names))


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


def _interrupt_state_ok(agent: Agent) -> bool:
    """False when Strands would refuse every chat: activated, without a well-formed proposal."""
    if not _interrupt_state(agent).get("activated"):
        return True
    try:
        pending = pending_approvals(agent)
    except (TypeError, ValueError, AttributeError):  # `Interrupt(**data)` on a tampered file
        return False
    return bool(pending) and all(is_proposal_reason(i.reason) for i in pending)


def _can_propose(request: FleetRequest, session_manager: SnapshotSessionManager | None) -> bool:
    """A proposal must survive the request: memory on, a user, and a store to write to."""
    return (
        session_manager is not None
        and request.work_orders is not None
        and request.user_hash is not None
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
) -> AgentAnswer:
    """Answer one question. Raises the backend failure a tool recorded, or a deadline error.

    With a `session_manager` (the memory is on), `history` is ignored: the conversation comes
    from the user's remembered snapshot instead."""
    propose = _can_propose(request, session_manager)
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
            return await _run(agent, prompt, request, deadline_s, language_of=message)
    return await _run(agent, message, request, deadline_s, language_of=message)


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
        model, session_manager, mcp_tools, propose=_can_propose(request, session_manager)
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
) -> AgentAnswer:
    """Invoke the agent within the deadline and turn its result into an `AgentAnswer`."""
    with Deadline(deadline_s) as deadline:
        result = await agent.invoke_async(
            prompt,
            invocation_state={INVOCATION_STATE_KEY: request},
            limits=request_limits(),
            cancel_signal=deadline.signal,
        )
    if request.failure is not None:
        raise request.failure
    if result.stop_reason == "cancelled" and deadline.expired:
        raise AgentDeadlineExceededError()

    usage = result.metrics.accumulated_usage
    tools_used = _unique(request.tools_used)
    # The cache counts are present only when Bedrock read or wrote the prompt cache.
    tokens = (
        usage.get("inputTokens", 0),
        usage.get("outputTokens", 0),
        usage.get("cacheReadInputTokens"),
        usage.get("cacheWriteInputTokens"),
    )
    if result.stop_reason == "interrupt":
        # The docs' loop: the run stopped on a proposal, so there is no FleetAnswer; a fixed
        # text and the interrupt itself go back instead.
        for interrupt in result.interrupts or []:
            if interrupt.name == APPROVAL_INTERRUPT:
                # The interrupted call gets no AfterToolCallEvent, so the audit hook did not
                # record it: name it here, it did run (up to the interrupt).
                return AgentAnswer(
                    approval_needed_answer(language_of),
                    False,
                    _unique([*tools_used, PROPOSAL_TOOL.tool_name]),
                    True,
                    result.stop_reason,
                    *tokens,
                    approval=interrupt,
                )
    structured = result.structured_output
    if isinstance(structured, FleetAnswer):
        answer = structured.answer.strip()[:MAX_ANSWER_CHARS]
        if answer:
            return AgentAnswer(
                answer, structured.refused, tools_used, True, result.stop_reason, *tokens
            )
    if result.stop_reason in PROVIDER_REFUSAL_STOP_REASONS:
        return AgentAnswer(
            refusal_answer(language_of), True, tools_used, True, result.stop_reason, *tokens
        )
    # A limit ended the run, or the answer was empty: a fixed, safe answer.
    return AgentAnswer(
        incomplete_answer(language_of), False, tools_used, False, result.stop_reason, *tokens
    )

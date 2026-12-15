"""The fleet assistant: assemble a Strands `Agent` for one question, run it, read its answer.

Role in the architecture: the heart of the service, called by `api/chat_pipeline.py` once the
request passed authentication, rate limits and the deterministic pre-check. Everything the agent
is made of is assembled here, so this file is the map of the Strands concepts used:

    Agent(
        model                   -> models/bedrock.py (shared BedrockModel, Nova Lite)
        system_prompt           -> prompts/fleet_assistant.md (+ tools/mcp/mongodb.py's note)
        tools                   -> tools/registry.py (six read-only tools)
                                   + the MongoDB MCP tools listed at startup (tools/mcp/)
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

Errors: model and network errors propagate (the API maps them to 503). A backend failure inside
a tool is re-raised here from `FleetRequest.failure`.
"""

import asyncio
import functools
from collections.abc import Sequence

from strands import Agent
from strands.models import Model
from strands.session import SnapshotSessionManager
from strands.types.content import Messages
from strands.types.exceptions import SnapshotException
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
from ..guardrails.fixed_answers import incomplete_answer, refusal_answer
from ..hooks.audit_log import AuditLog
from ..hooks.mcp_result_wrapper import McpResultWrapper
from ..hooks.tool_guard import ToolGuard
from ..prompts.loader import load_prompt
from ..resilience.limits import MAX_ANSWER_CHARS, Deadline, request_limits
from ..resilience.retry import model_retry_strategy
from ..tools.mcp.mongodb import PROMPT_NOTE as MCP_PROMPT_NOTE
from ..tools.registry import ALL_TOOLS, ALLOWED_TOOL_NAMES
from .answer import ANSWER_TOOL_NAME, AgentAnswer, FleetAnswer

_log = get_logger("memory")

PROMPT_NAME = "fleet_assistant"
# A provider-side safety block (Bedrock guardrail or content filter) counts as a refusal.
PROVIDER_REFUSAL_STOP_REASONS = frozenset({"guardrail_intervened", "content_filtered"})


class AgentDeadlineExceededError(Exception):
    """The per-request deadline cancelled the run (the API answers 504)."""


AGENT_ID = "fleet_assistant"  # part of the memory's storage keys: keep it stable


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
) -> Agent:
    mcp_names = frozenset(tool.tool_name for tool in mcp_tools)
    allowed = ALLOWED_TOOL_NAMES | mcp_names
    return Agent(
        model=model,
        messages=history,
        tools=[*ALL_TOOLS, *mcp_tools],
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
    model: Model, session_manager: SnapshotSessionManager, mcp_tools: Sequence[AgentTool] = ()
) -> Agent:
    """An agent restored from the user's memory, off the event loop (see the module header)."""
    build = functools.partial(
        build_fleet_agent, model, [], mcp_tools=mcp_tools, session_manager=session_manager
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
    if session_manager is None:
        agent = build_fleet_agent(model, history_to_messages(history), mcp_tools=mcp_tools)
    else:
        agent = await build_remembering_agent(model, session_manager, mcp_tools)
    with Deadline(deadline_s) as deadline:
        result = await agent.invoke_async(
            message,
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
    tokens = {
        "input_tokens": usage.get("inputTokens", 0),
        "output_tokens": usage.get("outputTokens", 0),
    }
    structured = result.structured_output
    if isinstance(structured, FleetAnswer):
        answer = structured.answer.strip()[:MAX_ANSWER_CHARS]
        if answer:
            return AgentAnswer(
                answer, structured.refused, tools_used, True, result.stop_reason, **tokens
            )
    if result.stop_reason in PROVIDER_REFUSAL_STOP_REASONS:
        return AgentAnswer(
            refusal_answer(message), True, tools_used, True, result.stop_reason, **tokens
        )
    # A limit ended the run, or the answer was empty: a fixed, safe answer.
    return AgentAnswer(
        incomplete_answer(message), False, tools_used, False, result.stop_reason, **tokens
    )

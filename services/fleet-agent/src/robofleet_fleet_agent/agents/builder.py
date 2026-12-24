"""The builder: assemble the Strands `Agent` of one request, fresh or restored from memory.

Role in the architecture: called by `agents/fleet_assistant.py` (the runs) for each question or
decision. Everything the agent is made of is assembled here, so this file is the map of what
goes into a Strands `Agent`:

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
    )

Strands concepts shown here: the `Agent` constructor, and the session manager's restore.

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
  in a row for some models (strands `models/bedrock.py`, `_separate_tool_result_turns`);
- an unreadable snapshot, or an unusable interrupt state (`agents/approval_state.py`), is
  deleted and the user's conversation starts afresh.
What is re-sent is bounded by the conversation manager's window (`MEMORY_WINDOW_MESSAGES`,
applied before each save). The session manager saves the new snapshot after the run.

**No console output.** `callback_handler=None`: the default handler would print the model's text
and tool calls to stdout.

Contents:
- `PROMPT_NAME`, `AGENT_ID`: the prompt file and the agent id (part of the memory's keys).
- `system_prompt`: the prompt file, plus the MongoDB note when its MCP tools are there.
- `build_fleet_agent`: a new `Agent` from a given history.
- `build_remembering_agent`: an `Agent` restored from the user's memory, off the event loop.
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
    build_conversation_manager,
)
from ..hooks.audit_log import AuditLog
from ..hooks.mcp_result_wrapper import McpResultWrapper
from ..hooks.tool_guard import ToolGuard
from ..prompts.loader import load_prompt
from ..resilience.retry import model_retry_strategy
from ..tools.mcp.mongodb import PROMPT_NOTE as MCP_PROMPT_NOTE
from ..tools.registry import ALL_TOOLS, PROPOSAL_TOOL, allowed_tool_names
from .answer import ANSWER_TOOL_NAME, FleetAnswer
from .approval_state import interrupt_state_ok

_log = get_logger("memory")

PROMPT_NAME = "fleet_assistant"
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
    propose: bool = False,
) -> Agent:
    mcp_names = frozenset(tool.tool_name for tool in mcp_tools)
    proposal = [PROPOSAL_TOOL] if propose else []
    allowed = allowed_tool_names(mcp_tools, propose=propose)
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
    if not interrupt_state_ok(agent):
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

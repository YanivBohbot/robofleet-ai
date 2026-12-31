"""Builds the Strands `Agent` of one request, with this user's memory.

`build_fleet_agent` is the whole recipe. Each argument of `Agent(...)` has its folder here:
`models/`, `tools/`, `prompts/`, `structured_output/`, `context/`, `hooks/`, `retries/`, `memory/`;
the handlers of `middleware/` are added just after. `build_remembering_agent` calls it, then repairs
what the saved conversation may hold (docs/memory.md).

Strands concept: the `Agent` constructor. An agent holds one conversation and refuses two calls at
once, so each request gets a NEW one; only the model is shared. With a `session_manager`, the
constructor also loads the user's last conversation: it reads a file, hence `asyncio.to_thread`.
"""

import asyncio
import functools
from collections.abc import Sequence

from strands import Agent
from strands.middleware import ExecuteToolStage, InvokeModelStage
from strands.models import Model
from strands.session import SnapshotSessionManager
from strands.types.content import Message
from strands.types.exceptions import SnapshotException
from strands.types.tools import AgentTool

from ..config.json_logs import get_logger
from .approval.pending_proposals import interrupt_state_ok, pending_approvals
from .context.question_context import turn_context_injector
from .context.recent_messages import build_context_manager
from .hooks.mcp_result_wrapper import McpResultWrapper
from .hooks.model_call_log import ModelCallLog
from .hooks.tool_call_log import AuditLog
from .hooks.tool_guard import ToolGuard
from .middleware.display_preferences import add_display_preferences
from .middleware.failed_tool_calls import BackendErrorMiddleware
from .middleware.mcp_restart import McpRestartMiddleware
from .prompts.load_instructions import system_prompt
from .retries.model_retries import model_retry_strategy
from .structured_output.fleet_answer import ANSWER_TOOL_NAME, FleetAnswer
from .tools.tool_list import ALL_TOOLS, ALLOWED_TOOL_NAMES, allowed_tool_names, writing_tools

_log = get_logger("memory")

AGENT_ID = "fleet_assistant"  # part of the memory's storage keys: keep it stable
NOT_JSON = "Value is not JSON serializable"
# The words Strands uses for the same purpose (`strands/models/bedrock.py`, 1.70.0).
TOOL_RESULT_RECEIVED = "Tool result received."


def build_fleet_agent(
    model: Model,
    session_manager: SnapshotSessionManager,
    mcp_tools: Sequence[AgentTool] = (),
    *,
    propose: bool = False,
    preferences: bool = False,
) -> Agent:
    mcp_names = frozenset(tool.tool_name for tool in mcp_tools)
    writing = writing_tools(propose=propose, preferences=preferences)
    allowed = allowed_tool_names(mcp_tools, propose=propose, preferences=preferences)
    agent = Agent(
        model=model,
        tools=[*ALL_TOOLS, *writing, *mcp_tools],
        system_prompt=system_prompt(mcp_tools, propose=propose, preferences=preferences),
        structured_output_model=FleetAnswer,
        callback_handler=None,
        context_manager=build_context_manager(),
        hooks=[
            ToolGuard(allowed, ANSWER_TOOL_NAME),
            AuditLog(allowed, ANSWER_TOOL_NAME),
            McpResultWrapper(mcp_names),
            ModelCallLog(),
        ],
        plugins=[turn_context_injector()],
        retry_strategy=model_retry_strategy(),
        name="fleet_assistant",
        agent_id=AGENT_ID,
        session_manager=session_manager,
    )
    # `Agent.__init__` has no middleware parameter: it is added on the built agent. Each handler
    # has its own tool names, so their order does not matter.
    agent.add_middleware(
        ExecuteToolStage,
        BackendErrorMiddleware(own=allowed - mcp_names, retryable=ALLOWED_TOOL_NAMES),
    )
    agent.add_middleware(ExecuteToolStage, McpRestartMiddleware(mcp_names))
    agent.add_middleware(InvokeModelStage.Input, add_display_preferences)
    return agent


def _is_broken_snapshot(error: Exception) -> bool:
    """Only an error the stored file causes: anything else must never delete a user's memory.

    A state that holds encoded bytes makes `load_snapshot` raise a plain `ValueError` (strands
    1.70.0, `strands/types/json_dict.py`). The text is the only way to tell it from the
    `ValueError` of a wrong setting, such as a file saved with `conversation_manager=`."""
    return isinstance(error, SnapshotException) or str(error).startswith(NOT_JSON)


def _is_usable(agent: Agent) -> bool:
    """False for a file Strands loaded, but that would then fail on every request.

    `agent.state` must be an object: `load_snapshot` accepts any JSON value. What is INSIDE our
    state is checked by `load_state` (`agent/state/fleet_state.py`)."""
    return isinstance(agent.state.get(), dict) and interrupt_state_ok(agent)


async def build_remembering_agent(
    model: Model,
    session_manager: SnapshotSessionManager,
    mcp_tools: Sequence[AgentTool] = (),
    *,
    propose: bool = False,
    preferences: bool = False,
) -> Agent:
    """An agent restored from the user's memory, off the event loop, then repaired."""
    build = functools.partial(
        build_fleet_agent,
        model,
        session_manager,
        mcp_tools,
        propose=propose,
        preferences=preferences,
    )
    try:
        agent = await asyncio.to_thread(build)
    except (SnapshotException, ValueError) as error:
        if not _is_broken_snapshot(error):
            raise
        # The stored snapshot is unreadable (an edited or truncated file, a schema Strands no
        # longer reads). Forget it and start this user's conversation afresh, instead of
        # failing every one of their requests until someone deletes the file by hand.
        _log.warning(
            "memory snapshot unreadable: conversation reset",
            extra={"fields": {"error_class": type(error).__name__}},
        )
        await session_manager.delete_session()
        agent = await asyncio.to_thread(build)
    if not _is_usable(agent):
        _log.warning("memory snapshot has an unusable state: conversation reset")
        await session_manager.delete_session()
        agent = await asyncio.to_thread(build)
    agent.system_prompt = system_prompt(mcp_tools, propose=propose, preferences=preferences)
    while (
        agent.messages
        and agent.messages[-1]["role"] == "user"
        and not any("toolResult" in block for block in agent.messages[-1]["content"])
    ):
        agent.messages.pop()  # an unanswered question, left by a failed run
    if agent.messages and agent.messages[-1]["role"] == "user":  # a tool result
        if pending_approvals(agent):
            # Left by a failed decision that was not undone: the next decision adds it again.
            agent.messages.pop()
        else:
            # Without an assistant message after it, the context manager would merge it with the
            # next question (docs/memory.md).
            closing = Message(role="assistant", content=[{"text": TOOL_RESULT_RECEIVED}])
            agent.messages.append(closing)
    return agent

"""Build the Strands `Agent` of one request, restored from the user's memory.

Called by `agent/run_agent.py` for each question or decision. Everything an agent is made of is
assembled here (model, prompt, tools, hooks, middleware, context manager, structured output,
retries, session manager); the parameter-by-parameter map is in `ARCHITECTURE.md`, section 4.5.

Strands concept: the `Agent` constructor. A Strands agent keeps its own `messages` and refuses
concurrent calls, so each request gets a NEW agent; only the model is shared. With a
`session_manager`, the constructor also restores the user's last snapshot (strands 1.70.0,
`strands/agent/agent.py`, `strands/session/snapshot_session_manager.py`).

- The restore reads a file, so `build_remembering_agent` builds the agent in `asyncio.to_thread`.
- After the restore: the prompt is set again from code, a dangling question is dropped, a last
  tool result is closed by a short assistant message, and a snapshot that cannot be used is
  reset (the reasons: ARCHITECTURE.md 4.5).
- A plugin adds context to each new question (`agent/turn_context.py`), and a middleware the
  saved display preferences to each call (`agent/display_preferences.py`).
- `callback_handler=None`: the default handler would print the model's text to stdout.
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
from ..memory.conversation_memory import build_context_manager
from ..monitoring.model_calls import ModelCallLog
from ..monitoring.tool_calls import AuditLog
from ..safety.tool_guard import ToolGuard
from ..tools.failed_calls import BackendErrorMiddleware
from ..tools.incident_notes.mcp_restart import McpRestartMiddleware
from ..tools.incident_notes.mcp_result_wrapper import McpResultWrapper
from ..tools.registry import ALL_TOOLS, ALLOWED_TOOL_NAMES, allowed_tool_names, writing_tools
from .answer import ANSWER_TOOL_NAME, FleetAnswer
from .display_preferences import add_display_preferences
from .instructions import system_prompt
from .model import model_retry_strategy
from .pending_proposals import interrupt_state_ok, pending_approvals
from .turn_context import turn_context_injector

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
    state is checked by `load_state` (`memory/agent_state.py`)."""
    return isinstance(agent.state.get(), dict) and interrupt_state_ok(agent)


async def build_remembering_agent(
    model: Model,
    session_manager: SnapshotSessionManager,
    mcp_tools: Sequence[AgentTool] = (),
    *,
    propose: bool = False,
    preferences: bool = False,
) -> Agent:
    """An agent restored from the user's memory, off the event loop (ARCHITECTURE.md 4.5)."""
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
        agent.messages.pop()  # an unanswered question (ARCHITECTURE.md 4.5)
    if agent.messages and agent.messages[-1]["role"] == "user":  # a tool result
        if pending_approvals(agent):
            # Left by a failed decision that was not undone: the next decision adds it again.
            agent.messages.pop()
        else:
            # Without an assistant message after it, the context manager would merge it with the
            # next question (ARCHITECTURE.md 4.5).
            closing = Message(role="assistant", content=[{"text": TOOL_RESULT_RECEIVED}])
            agent.messages.append(closing)
    return agent

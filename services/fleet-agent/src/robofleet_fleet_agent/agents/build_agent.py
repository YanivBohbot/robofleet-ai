"""Build the Strands `Agent` of one request, fresh or restored from the user's memory.

Called by `agents/run_agent.py` for each question or decision. Everything an agent is made of is
assembled here (model, prompt, tools, hooks, middleware, conversation manager, structured output,
retries, session manager); the parameter-by-parameter map is in `ARCHITECTURE.md`, section 4.5.

Strands concept: the `Agent` constructor. A Strands agent keeps its own `messages` and refuses
concurrent calls, so each request gets a NEW agent; only the model is shared. With a
`session_manager`, the constructor also restores the user's last snapshot (strands 1.70.0,
`strands/agent/agent.py`, `strands/session/snapshot_session_manager.py`).

- The restore reads a file, so `build_remembering_agent` builds the agent in `asyncio.to_thread`.
- After the restore: the prompt is set again from code, a dangling question is dropped, and an
  unreadable snapshot is reset (the reasons: ARCHITECTURE.md 4.5).
- `callback_handler=None`: the default handler would print the model's text to stdout.
"""

import asyncio
import functools
from collections.abc import Sequence

from strands import Agent
from strands.middleware import ExecuteToolStage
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
from ..middleware.backend_errors import BackendErrorMiddleware
from ..middleware.mcp_restart import McpRestartMiddleware
from ..prompts.loader import load_prompt
from ..resilience.retry import model_retry_strategy
from ..tools.mcp.mongodb import PROMPT_NOTE as MCP_PROMPT_NOTE
from ..tools.registry import ALL_TOOLS, ALLOWED_TOOL_NAMES, PROPOSAL_TOOL, allowed_tool_names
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
    agent = Agent(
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
    # `Agent.__init__` has no middleware parameter: it is added on the built agent. Each handler
    # has its own tool names, so their order does not matter.
    agent.add_middleware(
        ExecuteToolStage,
        BackendErrorMiddleware(own=allowed - mcp_names, retryable=ALLOWED_TOOL_NAMES),
    )
    agent.add_middleware(ExecuteToolStage, McpRestartMiddleware(mcp_names))
    return agent


async def build_remembering_agent(
    model: Model,
    session_manager: SnapshotSessionManager,
    mcp_tools: Sequence[AgentTool] = (),
    *,
    propose: bool = False,
) -> Agent:
    """An agent restored from the user's memory, off the event loop (ARCHITECTURE.md 4.5)."""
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
        agent.messages.pop()  # an unanswered question (ARCHITECTURE.md 4.5)
    return agent

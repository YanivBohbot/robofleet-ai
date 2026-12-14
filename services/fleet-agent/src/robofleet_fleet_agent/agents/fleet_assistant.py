"""The fleet assistant: assemble a Strands `Agent` for one question, run it, read its answer.

Role in the architecture: the heart of the service, called by `api/chat_pipeline.py` once the
request passed authentication, rate limits and the deterministic pre-check. Everything the agent
is made of is assembled here, so this file is the map of the Strands concepts used:

    Agent(
        model                   -> models/bedrock.py (shared BedrockModel, Nova Lite)
        system_prompt           -> prompts/fleet_assistant.md
        tools                   -> tools/registry.py (six read-only tools)
        hooks                   -> hooks/tool_guard.py, hooks/audit_log.py
        conversation_manager    -> context/conversation.py
        structured_output_model -> agents/answer.py (FleetAnswer)
        retry_strategy          -> resilience/retry.py
    ).invoke_async(question,
        invocation_state -> context/request_context.py (the caller's token, never in a message)
        limits, cancel_signal -> resilience/limits.py)

**A new Agent per request.** A Strands `Agent` keeps its own `messages` and refuses a second
concurrent call by default (`ConcurrencyException`, strands 1.69.0 `Agent.__init__`
`concurrent_invocation_mode`). Each question has its own history, so each one gets its own agent;
only the model (and its boto3 client) is shared. Building an agent is cheap (no network).

**No console output.** `callback_handler=None`: the default handler would print the model's text
and tool calls to stdout.

Errors: model and network errors propagate (the API maps them to 503). A backend failure inside
a tool is re-raised here from `FleetRequest.failure`.
"""

from collections.abc import Sequence

from strands import Agent
from strands.models import Model
from strands.types.content import Messages

from ..context.conversation import HistoryRole, build_conversation_manager, history_to_messages
from ..context.request_context import INVOCATION_STATE_KEY, FleetRequest
from ..guardrails.fixed_answers import incomplete_answer, refusal_answer
from ..hooks.audit_log import AuditLog
from ..hooks.tool_guard import ToolGuard
from ..prompts.loader import load_prompt
from ..resilience.limits import MAX_ANSWER_CHARS, Deadline, request_limits
from ..resilience.retry import model_retry_strategy
from ..tools.registry import ALL_TOOLS, ALLOWED_TOOL_NAMES
from .answer import ANSWER_TOOL_NAME, AgentAnswer, FleetAnswer

PROMPT_NAME = "fleet_assistant"
# A provider-side safety block (Bedrock guardrail or content filter) counts as a refusal.
PROVIDER_REFUSAL_STOP_REASONS = frozenset({"guardrail_intervened", "content_filtered"})


class AgentDeadlineExceededError(Exception):
    """The per-request deadline cancelled the run (the API answers 504)."""


def build_fleet_agent(model: Model, history: Messages) -> Agent:
    return Agent(
        model=model,
        messages=history,
        tools=list(ALL_TOOLS),
        system_prompt=load_prompt(PROMPT_NAME),
        structured_output_model=FleetAnswer,
        callback_handler=None,
        conversation_manager=build_conversation_manager(),
        hooks=[
            ToolGuard(ALLOWED_TOOL_NAMES, ANSWER_TOOL_NAME),
            AuditLog(ALLOWED_TOOL_NAMES, ANSWER_TOOL_NAME),
        ],
        retry_strategy=model_retry_strategy(),
        name="fleet_assistant",
    )


def _unique(names: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(names))


async def run_fleet_agent(
    model: Model,
    *,
    message: str,
    history: Sequence[tuple[HistoryRole, str]],
    request: FleetRequest,
    deadline_s: float,
) -> AgentAnswer:
    """Answer one question. Raises the backend failure a tool recorded, or a deadline error."""
    agent = build_fleet_agent(model, history_to_messages(history))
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

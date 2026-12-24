"""The agent's structured answer (`FleetAnswer`) and what the API gets back (`AgentAnswer`).

Role in the architecture: the contract between the model and the code. The model must end with
`FleetAnswer {answer, refused}` (Strands `structured_output_model`), so the API never has to
parse free text. `refused` is the SECOND safety layer, after the deterministic pre-check of
`guardrails/refusal.py`: it catches indirect control requests the pre-check lets through.

`AgentAnswer.approval` (ADR-0020) is the Strands `Interrupt` a run stopped on (the maintenance
proposal), as `result.interrupts` gives it: the API turns it into `needs_approval`.

`answer_from_result` reads a finished Strands `AgentResult` (`stop_reason`, `interrupts`,
`structured_output`, `metrics.accumulated_usage`; strands 1.70.0 `strands/agent/agent_result.py`)
into an `AgentAnswer`, the way the docs' interrupt loop does (`agents/fleet_assistant.py` header):
a proposal, the model's `FleetAnswer`, or a fixed text (provider refusal, limit, empty answer).
"""

from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, Field
from strands.agent import AgentResult
from strands.interrupt import Interrupt

from ..guardrails.fixed_answers import approval_needed_answer, incomplete_answer, refusal_answer
from ..resilience.limits import MAX_ANSWER_CHARS
from ..tools.registry import PROPOSAL_TOOL
from ..tools.sql.propose_maintenance import APPROVAL_INTERRUPT

# A provider-side safety block (Bedrock guardrail or content filter) counts as a refusal.
PROVIDER_REFUSAL_STOP_REASONS = frozenset({"guardrail_intervened", "content_filtered"})


class FleetAnswer(BaseModel):
    """Your final answer to the user. Call this exactly once, at the end."""

    answer: str = Field(
        description="The answer shown to the user, in plain text (no Markdown), in the user's "
        "language."
    )
    refused: bool = Field(
        description="true only if you declined the request (a request to control a robot or a "
        "mission, or anything outside read-only fleet questions); false otherwise."
    )


ANSWER_TOOL_NAME = FleetAnswer.__name__  # Strands names the structured-output tool after the class


@dataclass(frozen=True)
class AgentAnswer:
    answer: str
    refused: bool
    tools_used: list[str]
    complete: bool  # False when a limit ended the run before a FleetAnswer
    stop_reason: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int | None  # prompt caching (models/bedrock.py); None: no cache use
    cache_write_tokens: int | None
    approval: Interrupt | None = None  # the interrupt, when the run stopped on a proposal


def _unique(names: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(names))


def answer_from_result(
    result: AgentResult, tools_called: Sequence[str], language_of: str
) -> AgentAnswer:
    """A finished run's `AgentAnswer`: the proposal, the FleetAnswer, or a fixed text.

    `tools_called`: the names the audit hook recorded (`FleetRequest.tools_used`)."""
    usage = result.metrics.accumulated_usage
    tools_used = _unique(tools_called)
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

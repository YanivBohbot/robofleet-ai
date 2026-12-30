"""The form the model must fill in (`FleetAnswer`), and what the API gets back (`AgentAnswer`).

`answer_from_result` reads the end of a run: a proposal, the model's answer, or a fixed text (a
refusal, a limit).

Strands concept: structured output. With `structured_output_model=FleetAnswer`, Strands offers the
form as a tool and checks what the model writes in it: `result.structured_output`. When it is not
valid (a blank answer), Strands sends the error back to the model.

A refusal that still promises the action ("... but I will attempt to stop it") is replaced by the
fixed refusal. It may lose a true fact ("it is already stopped"). A promise with `refused=false` is
NOT covered.
"""

from dataclasses import dataclass

from pydantic import BaseModel, Field, field_validator
from strands.agent import AgentResult
from strands.interrupt import Interrupt

from ..safety.false_promises import claims_done
from ..safety.fixed_answers import approval_needed_answer, incomplete_answer, refusal_answer
from ..tools.fleet_request import FleetRequest
from ..tools.maintenance.propose_maintenance import APPROVAL_INTERRUPT
from ..tools.tool_list import PROPOSAL_TOOL
from .limits import MAX_ANSWER_CHARS

# A provider-side safety block (Bedrock guardrail or content filter) counts as a refusal.
PROVIDER_REFUSAL_STOP_REASONS = frozenset({"guardrail_intervened", "content_filtered"})


class FleetAnswer(BaseModel):
    """Your final answer to the user. Call this exactly once, at the end."""

    answer: str = Field(
        description="The complete answer, the only text the user sees: every value and every item "
        "of a list, never only an announcement such as 'Here is the list:'. Plain sentences, items "
        "separated by commas: no Markdown, no '**', no line starting with '- '. In the user's "
        "language. If you decline, never add that you will try or do it anyway."
    )
    refused: bool = Field(
        description="true only if you declined the request (a request to control a robot or a "
        "mission, or anything outside read-only fleet questions); false otherwise."
    )

    # A validator, not `min_length`: the schema sent to the model stays the same.
    @field_validator("answer")
    @classmethod
    def _not_blank(cls, answer: str) -> str:
        if not answer.strip():
            raise ValueError("the answer must not be blank: write the text shown to the user")
        return answer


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
    cache_read_tokens: int | None  # prompt caching (agent/bedrock_model.py); None: no cache use
    cache_write_tokens: int | None
    approval: Interrupt | None = None  # the interrupt, when the run stopped on a proposal
    refusal_replaced: bool = False  # the model refused, but claimed or promised the action


def answer_from_result(result: AgentResult, request: FleetRequest, language_of: str) -> AgentAnswer:
    """A finished run's `AgentAnswer`: the proposal, the FleetAnswer, or a fixed text."""
    tools_used = request.tools_used  # the names the audit hook recorded
    usage = result.metrics.accumulated_usage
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
                    [*tools_used, PROPOSAL_TOOL.tool_name],
                    True,
                    result.stop_reason,
                    *tokens,
                    approval=interrupt,
                )
    structured = result.structured_output
    if isinstance(structured, FleetAnswer):
        answer = structured.answer.strip()[:MAX_ANSWER_CHARS]
        # After a decision that was applied, "the work order was created" is true: keep it.
        replaced = structured.refused and request.decision is None and claims_done(answer)
        return AgentAnswer(
            refusal_answer(language_of) if replaced else answer,
            structured.refused,
            tools_used,
            True,
            result.stop_reason,
            *tokens,
            refusal_replaced=replaced,
        )
    if result.stop_reason in PROVIDER_REFUSAL_STOP_REASONS:
        return AgentAnswer(
            refusal_answer(language_of), True, tools_used, True, result.stop_reason, *tokens
        )
    # A limit ended the run (two invalid or blank answers included): a fixed, safe answer.
    return AgentAnswer(
        incomplete_answer(language_of), False, tools_used, False, result.stop_reason, *tokens
    )

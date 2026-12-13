"""The agent's structured answer (`FleetAnswer`) and what the API gets back (`AgentAnswer`).

Role in the architecture: the contract between the model and the code. The model must end with
`FleetAnswer {answer, refused}` (Strands `structured_output_model`), so the API never has to
parse free text. `refused` is the SECOND safety layer, after the deterministic pre-check of
`guardrails/refusal.py`: it catches indirect control requests the pre-check lets through.
"""

from dataclasses import dataclass

from pydantic import BaseModel, Field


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

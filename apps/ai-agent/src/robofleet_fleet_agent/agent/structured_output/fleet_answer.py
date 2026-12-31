"""The form the model must fill in to answer: `FleetAnswer`.

Strands concept: structured output. With `structured_output_model=FleetAnswer`, Strands offers the
form as a tool and checks what the model writes in it. When it is not valid (a blank answer),
Strands sends the error back to the model.

The model reads the docstring and the descriptions of the class: they are part of the prompt.
"""

from pydantic import BaseModel, Field, field_validator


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

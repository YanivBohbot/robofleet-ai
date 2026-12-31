"""The structured answer: a blank one is refused, and the model is told so it can correct it."""

import pytest
from fleet_agent_fakes import ScriptedModel, final_answer, run_agent, tool_call
from pydantic import ValidationError

from robofleet_fleet_agent.agent.structured_output.fleet_answer import FleetAnswer
from robofleet_fleet_agent.safety.fixed_answers import INCOMPLETE_ANSWERS

BLANKS = ["", "   ", "\n\t "]


@pytest.mark.parametrize("blank", BLANKS)
def test_a_blank_answer_is_not_a_fleet_answer(blank: str) -> None:
    with pytest.raises(ValidationError, match="must not be blank"):
        FleetAnswer(answer=blank, refused=False)


def test_an_answer_is_kept_as_written() -> None:
    assert FleetAnswer(answer=" Robot 4. ", refused=False).answer == " Robot 4. "


def test_the_schema_sent_to_the_model_has_no_new_constraint() -> None:
    # Written out: a change of what the model reads here must be a choice, checked by the eval.
    model = ScriptedModel([final_answer("ok")])
    run_agent(model)
    [spec] = [spec for spec in model.calls[0]["tool_specs"] if spec["name"] == "FleetAnswer"]
    assert spec["inputSchema"]["json"] == {
        "type": "object",
        "title": "FleetAnswer",
        "description": "Your final answer to the user. Call this exactly once, at the end.",
        "properties": {
            "answer": {
                "description": "The complete answer, the only text the user sees: every value "
                "and every item of a list, never only an announcement such as 'Here is the "
                "list:'. Plain sentences, items separated by commas: no Markdown, no '**', no "
                "line starting with '- '. In the user's language. If you decline, never "
                "add that you will try or do it anyway.",
                "title": "Answer",
                "type": "string",
            },
            "refused": {
                "description": "true only if you declined the request (a request to control a "
                "robot or a mission, or anything outside read-only fleet questions); false "
                "otherwise.",
                "title": "Refused",
                "type": "boolean",
            },
        },
        "required": ["answer", "refused"],
    }


def test_the_model_corrects_a_blank_answer() -> None:
    model = ScriptedModel([final_answer("  ")], [final_answer("Robot 4 is charging.")])
    answer, _ = run_agent(model)
    assert answer.answer == "Robot 4 is charging."
    assert answer.complete is True
    assert "must not be blank" in model.tool_results()[0]


def test_two_blank_answers_give_the_fixed_incomplete_answer() -> None:
    model = ScriptedModel([final_answer("")], [final_answer("  ", refused=True)])
    answer, _ = run_agent(model)
    assert answer.answer == INCOMPLETE_ANSWERS["en"]
    assert answer.complete is False
    assert answer.refused is False
    assert answer.stop_reason == "limit_structured_output_attempts"
    assert len(model.calls) == 2  # bounded: no third model call


def test_a_blank_answer_after_a_tool_call_is_corrected_too() -> None:
    model = ScriptedModel(
        [tool_call("get_fleet_live_state")], [final_answer("")], [final_answer("Robot 4.")]
    )
    answer, _ = run_agent(model)
    assert answer.answer == "Robot 4."
    assert answer.tools_used == ["get_fleet_live_state"]

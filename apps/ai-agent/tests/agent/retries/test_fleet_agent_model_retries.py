"""The second try of Strands: an answer the model wrote badly is asked again, once."""

from botocore.exceptions import EventStreamError
from fleet_agent_fakes import ScriptedModel, final_answer, run_agent

from robofleet_fleet_agent.agent.retries.model_retries import model_retry_strategy


def stream_error(code: str) -> EventStreamError:
    return EventStreamError({"Error": {"Code": code, "Message": "from AWS"}}, "ConverseStream")


def test_an_answer_the_model_wrote_badly_is_asked_once_more() -> None:
    # Nova Lite, 2 of 12 long answers (2026-12-30): "Model produced invalid sequence as part of
    # ToolUse". AWS says: "A streaming error occurred. Retry your request."
    model = ScriptedModel(
        [final_answer("Robot 2 is moving.")],
        first_errors=[stream_error("modelStreamErrorException")],
    )
    answer, _ = run_agent(model, message="Bring everything about robot 2")
    assert answer.answer == "Robot 2 is moving."
    assert len(model.calls) == 2


def test_only_once_and_no_other_streaming_error() -> None:
    strategy = model_retry_strategy()
    assert strategy._max_attempts == 2
    assert strategy.is_retryable(stream_error("modelStreamErrorException"))
    assert not strategy.is_retryable(stream_error("validationException"))
    assert not strategy.is_retryable(ValueError())

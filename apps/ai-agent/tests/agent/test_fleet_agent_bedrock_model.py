"""The model: prompt caching on, with the cache points Nova accepts, and the two retry layers.

No network: building a `BedrockModel` only creates the boto3 client, and `format_request` builds
the Converse request locally (strands 1.70.0, `strands/models/bedrock.py`).
"""

from typing import Any

import pytest
from botocore.exceptions import EventStreamError
from fleet_agent_fakes import ScriptedModel, final_answer, make_settings, run_agent

from robofleet_fleet_agent.agent.bedrock_model import (
    bedrock_client_config,
    build_bedrock_model,
    model_retry_strategy,
)
from robofleet_fleet_agent.config.settings import NOVA_LITE, NOVA_MICRO

TOOL_SPEC: Any = {
    "name": "get_fleet_live_state",
    "description": "Latest live state.",
    "inputSchema": {"json": {"type": "object", "properties": {}}},
}


@pytest.mark.parametrize("model_id", [NOVA_LITE, NOVA_MICRO])
def test_the_model_caches_the_system_prompt_and_not_the_tools(model_id: str) -> None:
    settings = make_settings().model_copy(update={"bedrock_model_id": model_id})
    model = build_bedrock_model(settings)

    cache_config = model.config.get("cache_config")
    assert cache_config is not None
    assert cache_config.strategy == "auto"
    assert cache_config.ttl is None  # Nova rejects a TTL

    request = model.format_request(
        messages=[{"role": "user", "content": [{"text": "Which robots need attention?"}]}],
        tool_specs=[TOOL_SPEC],
        system_prompt_content=[{"text": "You are the fleet assistant."}],
    )
    assert request["system"][-1] == {"cachePoint": {"type": "default"}}
    assert all("cachePoint" not in tool for tool in request["toolConfig"]["tools"])
    user_content = request["messages"][-1]["content"]
    assert any("cachePoint" in block for block in user_content)


def test_botocore_has_timeouts_and_bounded_retries() -> None:
    config = bedrock_client_config()
    assert config.connect_timeout == 5
    assert config.read_timeout == 20
    assert config.retries == {"max_attempts": 3, "mode": "standard"}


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

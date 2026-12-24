"""Model factory: the Strands `BedrockModel` shared by every request (Amazon Nova, ADR-0017).

The only place that knows which LLM the agent talks to. One model is built at startup (its boto3
client is thread-safe); each request builds its own `Agent` around it.

Strands concept: a model provider. `BedrockModel(model_id, region_name, boto_client_config,
temperature, max_tokens, cache_config)` calls the Bedrock Converse API (strands 1.70.0,
`strands/models/bedrock.py`; `CacheConfig` in `strands/models/model.py`).

- Nova Lite by default, Nova Micro allowed (`config/settings.py` refuses others); temperature
  0.1, 800 output tokens per call, timeouts and retries from `resilience/retry.py`.
- Nova has no native structured output: Strands forces the `FleetAnswer` tool (checked live).
- `CacheConfig(strategy="auto")`: cache points after the system prompt and recent user text,
  matched on an exact prefix, so the shared prompt holds no per-user data.
"""

from strands.models import BedrockModel, CacheConfig

from ..config.settings import FleetAgentSettings
from ..resilience.limits import MAX_OUTPUT_TOKENS_PER_CALL
from ..resilience.retry import bedrock_client_config

TEMPERATURE = 0.1


def build_bedrock_model(settings: FleetAgentSettings) -> BedrockModel:
    return BedrockModel(
        model_id=settings.bedrock_model_id,
        region_name=settings.aws_region,
        boto_client_config=bedrock_client_config(),
        temperature=TEMPERATURE,
        max_tokens=MAX_OUTPUT_TOKENS_PER_CALL,
        cache_config=CacheConfig(strategy="auto"),
    )


def aws_credentials_available() -> bool:
    """True when boto3's standard chain finds credentials. Their values are never read here."""
    import boto3  # local import: only the production startup path needs it

    return boto3.Session().get_credentials() is not None

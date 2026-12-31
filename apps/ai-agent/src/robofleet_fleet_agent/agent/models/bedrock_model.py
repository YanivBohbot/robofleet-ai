"""The model: Amazon Nova on Bedrock, and how long a call may take (ADR-0017).

The only file that knows which model answers. One is built at startup and shared by all requests.

Strands concept: a model provider (`BedrockModel`), given to the agent as `model`.

- The prompt cache makes a repeated prompt cheaper, when its start is exactly the same: no data of
  a user goes in the instructions.
- botocore tries a refused call again, here. Strands tries an answer that has begun and then fails:
  `agent/retries/model_retries.py`.
"""

from botocore.config import Config
from strands.models import BedrockModel, CacheConfig

from ...config.settings import FleetAgentSettings
from ..limits import MAX_OUTPUT_TOKENS_PER_CALL

TEMPERATURE = 0.1
BEDROCK_CONNECT_TIMEOUT_S = 5
BEDROCK_READ_TIMEOUT_S = 20
BOTOCORE_MAX_ATTEMPTS = 3


def build_bedrock_model(settings: FleetAgentSettings) -> BedrockModel:
    return BedrockModel(
        model_id=settings.bedrock_model_id,
        region_name=settings.aws_region,
        boto_client_config=bedrock_client_config(),
        temperature=TEMPERATURE,
        max_tokens=MAX_OUTPUT_TOKENS_PER_CALL,
        cache_config=CacheConfig(strategy="auto"),
    )


def bedrock_client_config() -> Config:
    """Passing a config replaces Strands' default one, so the timeouts are set here explicitly."""
    return Config(
        connect_timeout=BEDROCK_CONNECT_TIMEOUT_S,
        read_timeout=BEDROCK_READ_TIMEOUT_S,
        retries={"max_attempts": BOTOCORE_MAX_ATTEMPTS, "mode": "standard"},
    )


def aws_credentials_available() -> bool:
    """True when boto3's standard chain finds credentials. Their values are never read here."""
    import boto3  # local import: only the production startup path needs it

    return boto3.Session().get_credentials() is not None

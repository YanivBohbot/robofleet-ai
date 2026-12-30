"""The model: Amazon Nova on Bedrock, how long a call may take, and what is tried again (ADR-0017).

The only file that knows which model answers. One is built at startup and shared by all requests.

Strands concept: a model provider (`BedrockModel`) and a retry strategy (`ModelRetryStrategy`).

- The prompt cache makes a repeated prompt cheaper, when its start is exactly the same: no data of
  a user goes in the instructions.
- Two layers try again: botocore when a call is refused, Strands when an answer that has begun
  fails: "too many requests", or an answer the model wrote badly. At most 3 x 2 = 6 calls.
"""

from botocore.config import Config
from botocore.exceptions import EventStreamError
from strands import ModelRetryStrategy
from strands.models import BedrockModel, CacheConfig

from ..config.settings import FleetAgentSettings
from .limits import MAX_OUTPUT_TOKENS_PER_CALL

TEMPERATURE = 0.1
BEDROCK_CONNECT_TIMEOUT_S = 5
BEDROCK_READ_TIMEOUT_S = 20
BOTOCORE_MAX_ATTEMPTS = 3
STRANDS_MAX_ATTEMPTS = 2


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


class RetryBadlyWrittenAnswer(ModelRetryStrategy):
    """Nova sometimes writes a long answer in a wrong form, and Bedrock stops it. AWS says to ask
    again, which Strands does not do by itself."""

    def is_retryable(self, exception: Exception) -> bool:
        if isinstance(exception, EventStreamError):
            return bool(exception.response["Error"]["Code"] == "modelStreamErrorException")
        return super().is_retryable(exception)


def model_retry_strategy() -> ModelRetryStrategy:
    """One more try, after 1 s. Strands' default (6 attempts, up to 240 s) could never fit the
    30 s deadline of a request."""
    return RetryBadlyWrittenAnswer(max_attempts=STRANDS_MAX_ATTEMPTS, initial_delay=1, max_delay=2)


def aws_credentials_available() -> bool:
    """True when boto3's standard chain finds credentials. Their values are never read here."""
    import boto3  # local import: only the production startup path needs it

    return boto3.Session().get_credentials() is not None

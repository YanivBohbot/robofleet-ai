"""The model: Amazon Nova on Bedrock, how its calls are bounded, and what is tried again (ADR-0017).

The only place that knows which LLM the agent talks to. One model is built at startup (its boto3
client is thread-safe); each request builds its own `Agent` around it.

Strands concept: a model provider, `BedrockModel` (the Bedrock Converse API), and a retry strategy,
`ModelRetryStrategy` (strands 1.70.0, `strands/models/bedrock.py`, `CacheConfig` in
`strands/models/model.py`, `strands/retry/model_retry_strategy.py`).

- Nova Lite by default, Nova Micro allowed (`config/settings.py` refuses others).
- Nova has no native structured output: Strands forces the `FleetAnswer` tool (checked live).
- `CacheConfig(strategy="auto")`: cache points after the system prompt and recent user text,
  matched on an exact prefix, so the shared prompt holds no per-user data.
- Two layers of retries, each for a case the other cannot see. botocore: throttling, 5xx and
  connection errors. Strands: throttling reported INSIDE the response stream, after botocore
  returned. Worst case 3 x 2 = 6 rejected (unbilled) calls, and the deadline still ends the request.
"""

from botocore.config import Config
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


def model_retry_strategy() -> ModelRetryStrategy:
    """One more try, after 1 s. Strands' default (6 attempts, up to 240 s) could never fit the
    30 s deadline of a request."""
    return ModelRetryStrategy(max_attempts=STRANDS_MAX_ATTEMPTS, initial_delay=1, max_delay=2)


def aws_credentials_available() -> bool:
    """True when boto3's standard chain finds credentials. Their values are never read here."""
    import boto3  # local import: only the production startup path needs it

    return boto3.Session().get_credentials() is not None

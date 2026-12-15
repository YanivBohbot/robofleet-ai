"""Model factory: the Strands `BedrockModel` used by every request (Amazon Nova, ADR-0017).

Role in the architecture: the only place that knows which LLM the agent talks to. One
`BedrockModel` is built at startup and shared by all requests (it holds a boto3 client, which is
thread-safe); each request builds its own `Agent` around it (`agents/fleet_assistant.py`).

- **Model id:** `FLEET_AGENT_BEDROCK_MODEL_ID`, Nova Lite by default, Nova Micro allowed
  (`config/settings.py` refuses anything else).
- **Credentials:** the standard boto3 chain (env, shared profile, SSO). Never read or logged here.
- **Settings:** temperature 0.1 (factual answers), at most 800 output tokens per call, the
  timeouts and retries of `resilience/retry.py`.
- **Structured answer on Nova:** Nova has no native structured output, so Strands registers the
  `FleetAnswer` schema as a tool and forces it with `toolChoice` when the model ends with plain
  text (strands 1.69.0, `strands/event_loop/event_loop.py` `_end_structured_output_turn`).
  Checked live with Nova Lite on 2026-12-13.

- **Prompt caching:** `cache_config=CacheConfig(strategy="auto")`, as in the docs (model
  providers, prompt caching). On Nova Lite and Nova Micro, "auto" resolves to cache points
  (`BedrockModel._cache_strategy`, `_NOVA_CACHE_POINT_MODELS`): one after the system prompt and
  up to three after the text of recent user messages; none on the tool definitions and no TTL,
  which Nova rejects. The cache token counts are logged per request (`api/routes.py`).
  Bedrock keeps cache entries per AWS account and matches only an exact prefix, so the shared
  system prompt must stay free of per-user data (tokens travel in `invocation_state`).

Verified BedrockModel parameters in strands 1.69.0 (`strands/models/bedrock.py`): `model_id`,
`region_name`, `boto_client_config`, `temperature`, `max_tokens`, `cache_config` (`CacheConfig`
from `strands.models`, defined in `strands/models/model.py`).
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

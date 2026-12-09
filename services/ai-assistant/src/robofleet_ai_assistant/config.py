"""Assistant configuration, from environment variables only (`.env.example` documents each one).

Run with `uv run --env-file .env robofleet-ai-assistant`: uv loads the file, so the service reads
only the process environment (no dotenv file of its own). An empty value counts as unset.

A missing `OPENAI_API_KEY` is not a configuration error: the service starts, `/health` answers,
and chat requests get a 503 (logged once at startup and on each refused request).
"""

import ipaddress
from collections.abc import Mapping
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Checked on 2026-12-09 at https://developers.openai.com/api/docs/models/gpt-6-luna: OpenAI's
# model for "cost-sensitive, high-volume workloads" ($0.1 / $0.5 per 1M input / output tokens),
# function calling and structured outputs supported, reasoning effort `none` supported.
DEFAULT_OPENAI_MODEL = "gpt-6-luna"
DEFAULT_BACKEND_URL = "http://127.0.0.1:3000"


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class AssistantSettings(BaseSettings):
    model_config = SettingsConfigDict(env_ignore_empty=True, extra="ignore", frozen=True)

    openai_api_key: SecretStr | None = None
    openai_model: str = Field(default=DEFAULT_OPENAI_MODEL, pattern=r"^[A-Za-z0-9._:-]{1,64}$")
    # The backend the tools call, with the caller's own token. Origin only.
    assistant_backend_url: str = DEFAULT_BACKEND_URL
    assistant_port: int = Field(default=8100, ge=1, le=65_535)
    # Per caller: one bucket per token before the backend check, one per user (JWT `sub`) after.
    assistant_rate_limit_per_minute: int = Field(default=10, ge=1, le=1_000)
    # Whole process: LLM-bound requests per minute (cost ceiling), and agent runs at once.
    assistant_global_llm_per_minute: int = Field(default=60, ge=1, le=10_000)
    assistant_max_concurrent_runs: int = Field(default=4, ge=1, le=64)

    @field_validator("assistant_backend_url")
    @classmethod
    def _backend_origin(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("must be an http:// or https:// origin with a host")
        if parts.username or parts.password:
            raise ValueError("must not contain credentials")
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            raise ValueError("must be an origin only (no path, query or fragment)")
        if parts.hostname == "localhost":
            # Windows resolves localhost to ::1 first, and the backend binds 127.0.0.1 (ADR-0013).
            raise ValueError("use 127.0.0.1, not localhost")
        # The callers' bearer tokens travel on this link: plain http only on the loopback.
        if parts.scheme == "http" and not _is_loopback(parts.hostname):
            raise ValueError("plain http is allowed only for 127.0.0.1 or ::1; use https")
        return f"{parts.scheme}://{parts.netloc}"

    def openai_api_key_value(self) -> str | None:
        return None if self.openai_api_key is None else self.openai_api_key.get_secret_value()


# LangSmith tracing would send prompts, robot data and answers to a third party (not approved,
# ADR-0016). The service refuses to start when any of these is set to a truthy value.
TRACING_VARIABLES = (
    "LANGSMITH_TRACING",
    "LANGSMITH_TRACING_V2",
    "LANGCHAIN_TRACING_V2",
    "LANGCHAIN_TRACING",
)
_FALSY = frozenset({"", "0", "false", "no", "off"})


def enabled_tracing_variables(environ: Mapping[str, str]) -> list[str]:
    """The tracing variables set to a truthy value (names only, never values)."""
    return [
        name for name in TRACING_VARIABLES if environ.get(name, "").strip().lower() not in _FALSY
    ]


def describe_errors(error: ValidationError) -> list[str]:
    """One line per invalid variable, naming it, without echoing its value (it may be secret)."""
    lines = []
    for item in error.errors(include_input=False, include_url=False, include_context=False):
        name = "_".join(str(part) for part in item["loc"]).upper()
        lines.append(f"{name}: {item['msg']}")
    return lines

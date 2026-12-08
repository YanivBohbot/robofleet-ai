"""Worker configuration, from environment variables only (`.env.example` documents each one).

Run with `uv run --env-file .env robofleet-telemetry-worker`: uv loads the file, so the worker reads
only the process environment (no dotenv file of its own). An empty value counts as unset.
"""

import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_HEALTH_FILE = Path(tempfile.gettempdir()) / "robofleet-telemetry-worker.health"


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_ignore_empty=True, extra="ignore", frozen=True)

    # 127.0.0.1, never localhost: on Windows localhost resolves to ::1 first (ADR-0013).
    kafka_bootstrap_servers: str = Field(default="127.0.0.1:9092", min_length=1)
    telemetry_group_id: str = Field(default="telemetry-ingest", min_length=1)
    # No credentials in the URL: the password comes from REDIS_PASSWORD, so the URL can be logged.
    redis_url: str = "redis://127.0.0.1:6379"
    redis_password: SecretStr | None = None
    worker_health_file: Path = DEFAULT_HEALTH_FILE
    telemetry_commit_every_records: int = Field(default=100, ge=1, le=10_000)
    telemetry_commit_interval_ms: int = Field(default=1000, ge=10, le=60_000)

    @field_validator("redis_url")
    @classmethod
    def _plain_redis_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in ("redis", "rediss") or not parts.hostname:
            raise ValueError("must be a redis:// or rediss:// URL with a host")
        if parts.username or parts.password:
            raise ValueError("must not contain credentials; set REDIS_PASSWORD instead")
        return value

    def redis_password_value(self) -> str | None:
        return None if self.redis_password is None else self.redis_password.get_secret_value()


def describe_errors(error: ValidationError) -> list[str]:
    """One line per invalid variable, naming it, without echoing its value (it may be secret)."""
    lines = []
    for item in error.errors(include_input=False, include_url=False, include_context=False):
        name = "_".join(str(part) for part in item["loc"]).upper()
        lines.append(f"{name}: {item['msg']}")
    return lines

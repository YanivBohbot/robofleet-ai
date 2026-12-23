"""Worker configuration, from environment variables only (`.env.example` documents each one).

Run with `uv run --env-file .env robofleet-telemetry-worker`: uv loads the file, so the worker reads
only the process environment (no dotenv file of its own). An empty value counts as unset.
"""

import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from pymongo.errors import ConfigurationError, InvalidURI
from pymongo.synchronous.uri_parser import parse_uri

DEFAULT_HEALTH_FILE = Path(tempfile.gettempdir()) / "robofleet-telemetry-worker.health"


class WorkerSettings(BaseSettings):
    # hide_input_in_errors: a ValidationError's own text would otherwise quote the rejected value.
    model_config = SettingsConfigDict(
        env_ignore_empty=True, extra="ignore", frozen=True, hide_input_in_errors=True
    )

    # 127.0.0.1, never localhost: on Windows localhost resolves to ::1 first (ADR-0013).
    kafka_bootstrap_servers: str = Field(default="127.0.0.1:9092", min_length=1)
    telemetry_group_id: str = Field(default="telemetry-ingest", min_length=1)
    # No credentials in the URL: the password comes from REDIS_PASSWORD, so the URL can be logged.
    redis_url: str = "redis://127.0.0.1:6379"
    redis_password: SecretStr | None = None
    worker_health_file: Path = DEFAULT_HEALTH_FILE
    telemetry_commit_every_records: int = Field(default=100, ge=1, le=10_000)
    telemetry_commit_interval_ms: int = Field(default=1000, ge=10, le=60_000)
    # Phase 2 step H2: the history store. No credentials in the URL (same rule as REDIS_URL): the
    # worker logs in as telemetry_writer with TELEMETRY_MONGO_WRITER_PASSWORD (required to run).
    telemetry_mongo_url: str = "mongodb://127.0.0.1:27017"
    telemetry_mongo_writer_password: SecretStr | None = None
    # The poll batch is the write batch: consume() returns up to this many records, or what came
    # within this wait, whichever comes first.
    telemetry_batch_max_records: int = Field(default=500, ge=1, le=10_000)
    telemetry_batch_max_wait_ms: int = Field(default=200, ge=10, le=5_000)
    # A record value, or its encoded history document, above this size is invalid (skipped, logged
    # with its offset and size only): it bounds the memory one record can take.
    telemetry_max_record_bytes: int = Field(default=65_536, ge=1_024, le=1_048_576)

    @field_validator("redis_url")
    @classmethod
    def _plain_redis_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in ("redis", "rediss") or not parts.hostname:
            raise ValueError("must be a redis:// or rediss:// URL with a host")
        if parts.username or parts.password:
            raise ValueError("must not contain credentials; set REDIS_PASSWORD instead")
        return value

    @field_validator("telemetry_mongo_url")
    @classmethod
    def _plain_mongo_url(cls, value: str) -> str:
        # Fixed messages: never the URL or the parser's text, which can quote it.
        if not value.isascii() or not value.startswith("mongodb://"):
            raise ValueError("must be a mongodb:// URL (mongodb+srv:// is not accepted)")
        try:
            parsed = parse_uri(value)  # no network I/O for the mongodb:// scheme
        except (InvalidURI, ConfigurationError, ValueError):
            raise ValueError("is not a valid MongoDB connection URL") from None
        if parsed["username"] or parsed["password"]:
            raise ValueError("must not contain credentials; set TELEMETRY_MONGO_WRITER_PASSWORD")
        for option in parsed["options"]:
            name = str(option).lower()
            # The worker sets the authentication itself; a *Password option (e.g.
            # tlsCertificateKeyFilePassword) would put a secret in a URL that gets logged.
            if name.startswith("auth") or name.endswith("password"):
                raise ValueError("must not set authentication or password options")
        if "localhost" in [str(host).lower() for host, _port in parsed["nodelist"]]:
            raise ValueError("use 127.0.0.1, not localhost")
        return value

    def mongo_hosts(self) -> list[str]:
        """The `host:port` list of TELEMETRY_MONGO_URL, the only part of it that is logged."""
        nodes = parse_uri(self.telemetry_mongo_url)["nodelist"]
        return [f"{host}:{port}" for host, port in nodes]

    def redis_password_value(self) -> str | None:
        return None if self.redis_password is None else self.redis_password.get_secret_value()

    def mongo_writer_password_value(self) -> str | None:
        password = self.telemetry_mongo_writer_password
        return None if password is None else password.get_secret_value()


def describe_errors(error: ValidationError) -> list[str]:
    """One line per invalid variable, naming it, without echoing its value (it may be secret)."""
    lines = []
    for item in error.errors(include_input=False, include_url=False, include_context=False):
        name = "_".join(str(part) for part in item["loc"]).upper()
        lines.append(f"{name}: {item['msg']}")
    return lines

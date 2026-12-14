"""Settings of the fleet agent, read from environment variables only (prefix `FLEET_AGENT_`).

Role in the architecture: the single place where configuration enters the service. Every other
module receives a `FleetAgentSettings` object; nothing else reads `os.environ` (except `main.py`,
which refuses to start when tracing variables are set). `.env.example` documents every variable.
`DbAdminSettings` is a second, separate class read ONLY by `db/apply.py` (the migration command):
the running service never loads the admin connection string or the reader password.

Run with `uv run --env-file .env robofleet-fleet-agent`: uv loads the file, so this module reads
only the process environment. An empty value counts as unset.

AWS credentials are NOT settings: boto3 finds them through its standard chain (environment, the
shared profile, SSO...). They are never read, logged or stored by this service.

PostgreSQL URLs are checked the way libpq will READ them, not the way they look: libpq lets query
parameters override the URL's user info (`?user=...&password=...`), and `service=`, `passfile=`
or `options=` pull settings from elsewhere. So `postgres_conninfo` parses the URL with psycopg's
`conninfo_to_dict` (psycopg 3.3.10, `psycopg/conninfo.py`, which calls libpq's
`PQconninfoParse`), refuses those keys, and the role checks use the EFFECTIVE `user`.
"""

import ipaddress
from collections.abc import Mapping
from urllib.parse import parse_qs, urlsplit

from psycopg import ProgrammingError
from psycopg.conninfo import conninfo_to_dict
from pydantic import Field, SecretStr, ValidationError, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Owner decision 2026-12-13 (ADR-0017): the cheapest Bedrock models. A new model id is a code
# change (and a cost decision), not an environment tweak, so the allowed ids are listed here.
NOVA_LITE = "us.amazon.nova-lite-v1:0"
NOVA_MICRO = "us.amazon.nova-micro-v1:0"
ALLOWED_MODEL_IDS = (NOVA_LITE, NOVA_MICRO)

DEFAULT_BACKEND_URL = "http://127.0.0.1:3000"
DEFAULT_KAFKA_BOOTSTRAP = "127.0.0.1:9092"
# The login role the RUNNING agent uses: USAGE on schema `fleet_agent`, SELECT on its one table,
# nothing else (created and kept in shape by `db/apply.py`). The runtime URL must name it.
READER_ROLE = "fleet_agent_reader"
MIN_READER_PASSWORD_CHARS = 12
# The reader password published in `.env.example`. Anyone can read it, so the migration command
# refuses to give it to the role unless FLEET_AGENT_ALLOW_DEV_SECRETS=true says "dev machine".
# Not a secret: the very value this check exists to refuse.
PUBLISHED_DEV_READER_PASSWORD = "fleet-agent-reader-dev-only"  # noqa: S105
# Keys that make libpq read settings from somewhere else (a service file, a password file) or
# change the session (`options`): refused wherever they come from.
REFUSED_CONNINFO_KEYS = ("service", "servicefile", "passfile", "options")
# Keys that must not come from the query string, because they would override the user info and
# host the checks below look at (`?user=robofleet` wins over `fleet_agent_reader@`).
REFUSED_QUERY_KEYS = ("user", "password", "host", "hostaddr")


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class FleetAgentSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FLEET_AGENT_", env_ignore_empty=True, extra="ignore", frozen=True
    )

    # --- HTTP --------------------------------------------------------------------------------
    port: int = Field(default=8100, ge=1, le=65_535)  # always bound on 127.0.0.1
    backend_url: str = DEFAULT_BACKEND_URL  # the NestJS API the tools call (GET only)

    # --- Model (Amazon Bedrock) ----------------------------------------------------------------
    bedrock_model_id: str = NOVA_LITE
    aws_region: str = Field(default="us-east-1", pattern=r"^[a-z]{2}(-[a-z]+)+-\d$")

    # --- Cost and abuse limits ------------------------------------------------------------------
    rate_limit_per_minute: int = Field(default=10, ge=1, le=1_000)  # per token, then per user
    # Backend token checks per minute, all callers together. Runs BEFORE the backend has said the
    # token is valid, so a flood of made-up tokens cannot hammer the backend through this service.
    # Tokens the backend accepted in the last `token_cache_ttl_s` seconds skip it (and the check).
    preauth_per_minute: int = Field(default=120, ge=1, le=10_000)
    # How long a token the backend accepted stays trusted without asking again (0 = always ask).
    # Short on purpose: a revoked token keeps reaching the model for at most this long.
    token_cache_ttl_s: int = Field(default=60, ge=0, le=300)
    global_llm_per_minute: int = Field(default=60, ge=1, le=10_000)  # whole process
    max_concurrent_runs: int = Field(default=4, ge=1, le=64)

    # --- Data sources of the SQL and Kafka tools -----------------------------------------------
    # The agent's own schema `fleet_agent` (it is its single writer, through `db/apply.py`). The
    # URL must log in as the read-only role `fleet_agent_reader`, never as the database owner.
    # Unset: the SQL tool answers "not configured". SecretStr: it holds a password, never logged.
    database_url: SecretStr | None = None
    kafka_bootstrap_servers: str = DEFAULT_KAFKA_BOOTSTRAP

    @field_validator("bedrock_model_id")
    @classmethod
    def _known_model(cls, value: str) -> str:
        if value not in ALLOWED_MODEL_IDS:
            raise ValueError(f"must be one of {', '.join(ALLOWED_MODEL_IDS)}")
        return value

    @field_validator("backend_url")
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

    @field_validator("database_url")
    @classmethod
    def _reader_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        if postgres_conninfo(value).get("user") != READER_ROLE:
            raise ValueError(f"must log in as the read-only role {READER_ROLE}")
        return value

    @field_validator("kafka_bootstrap_servers")
    @classmethod
    def _no_localhost(cls, value: str) -> str:
        if "localhost" in value.lower():
            raise ValueError("use 127.0.0.1, not localhost (ADR-0013)")
        return value

    def database_url_value(self) -> str | None:
        return None if self.database_url is None else self.database_url.get_secret_value()


def postgres_conninfo(value: SecretStr) -> dict[str, str]:
    """The parameters libpq will really use, after the shared checks.

    Raises ValueError with a fixed message: never the URL, never libpq's parse error (whose text
    can quote the whole URL, password included). The `user` key is required, because without it
    libpq falls back to PGUSER or the OS user and the role checks would mean nothing."""
    raw = value.get_secret_value()
    # Python's urlsplit and libpq do not agree on what follows a `#` (a fragment for one, part of
    # the URL for the other), so a `#?user=...` could hide parameters from the query-key check
    # below. A URL has no use for it: a `#` in a password must be written `%23`.
    if "#" in raw:
        raise ValueError("must not contain '#' (write it %23 in a password)")
    try:
        parts = urlsplit(raw)
    except ValueError:
        raise ValueError("is not a valid PostgreSQL connection URL") from None
    if parts.scheme not in ("postgresql", "postgres"):
        raise ValueError("must be a postgresql:// URL with a host")
    try:
        query_keys = set(parse_qs(parts.query, keep_blank_values=True))
        params = {key: str(val) for key, val in conninfo_to_dict(raw).items()}
    except (ProgrammingError, ValueError):
        raise ValueError("is not a valid PostgreSQL connection URL") from None
    refused = [key for key in REFUSED_CONNINFO_KEYS if key in params]
    refused += [key for key in REFUSED_QUERY_KEYS if key in query_keys]
    if refused:
        raise ValueError(f"must not set {', '.join(sorted(set(refused)))}")
    # The host checks read what libpq will use, not what urlsplit saw.
    hosts = [host.strip().lower() for host in params.get("host", "").split(",")]
    if not all(hosts):  # no host (libpq would pick a default socket) or an empty one in a list
        raise ValueError("must be a postgresql:// URL with a host")
    if "localhost" in hosts:
        raise ValueError("use 127.0.0.1, not localhost")
    if not params.get("user"):
        raise ValueError("must name its user in the URL (user@host)")
    return params


class DbAdminSettings(BaseSettings):
    """What `robofleet-fleet-agent-db` needs, and ONLY it: the owner's connection and the
    password to give the reader role. There is deliberately no fallback to
    `FLEET_AGENT_DATABASE_URL`: the runtime URL is the reader, which cannot migrate anything."""

    model_config = SettingsConfigDict(
        env_prefix="FLEET_AGENT_", env_ignore_empty=True, extra="ignore", frozen=True
    )

    db_admin_url: SecretStr | None = None
    # Declared BEFORE the password: pydantic validates fields in order, so the password's
    # validator can read this flag from `info.data`.
    allow_dev_secrets: bool = False
    db_reader_password: SecretStr | None = None

    @field_validator("db_admin_url")
    @classmethod
    def _admin_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and postgres_conninfo(value).get("user") == READER_ROLE:
            raise ValueError(f"must be the schema owner, not {READER_ROLE}")
        return value

    @field_validator("db_reader_password")
    @classmethod
    def _reader_password(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        if value is None:
            return None
        password = value.get_secret_value()
        if len(password) < MIN_READER_PASSWORD_CHARS:
            raise ValueError(f"must be at least {MIN_READER_PASSWORD_CHARS} characters")
        if password == PUBLISHED_DEV_READER_PASSWORD and not info.data.get("allow_dev_secrets"):
            raise ValueError(
                "is the published dev-only example; choose another, or set "
                "FLEET_AGENT_ALLOW_DEV_SECRETS=true on a dev machine"
            )
        return value


# Tracing would ship prompts, robot data and answers to a third party nobody approved. The
# service refuses to start when one of these is set to a truthy value (names only are logged).
TRACING_FLAG_VARIABLES = (
    "LANGSMITH_TRACING",
    "LANGSMITH_TRACING_V2",
    "LANGCHAIN_TRACING_V2",
    "LANGCHAIN_TRACING",
)
# Any non-empty value of these means "export somewhere": OpenTelemetry exporters (Strands creates
# spans through the OTel API). LANGFUSE_BASE_URL is refused too: strands 1.69.0 has no Langfuse
# exporter, but it reads that variable (and "langfuse" in the two OTLP endpoint variables) to
# shape its span attributes (`strands/telemetry/tracer.py`, `Tracer.is_langfuse`), a sign that
# someone meant to export.
TRACING_DESTINATION_VARIABLES = (
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
    "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT",
    "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT",
    "OTEL_TRACES_EXPORTER",
    "OTEL_METRICS_EXPORTER",
    "OTEL_LOGS_EXPORTER",
    "LANGFUSE_BASE_URL",
)
_FALSY = frozenset({"", "0", "false", "no", "off", "none"})


def enabled_tracing_variables(environ: Mapping[str, str]) -> list[str]:
    """The tracing variables that would send data out (names only, never values)."""
    flags = [
        name
        for name in TRACING_FLAG_VARIABLES
        if environ.get(name, "").strip().lower() not in _FALSY
    ]
    destinations = [
        name
        for name in TRACING_DESTINATION_VARIABLES
        if environ.get(name, "").strip().lower() not in _FALSY
    ]
    return flags + destinations


def describe_errors(error: ValidationError) -> list[str]:
    """One line per invalid variable, naming it, without echoing its value (it may be secret)."""
    lines = []
    for item in error.errors(include_input=False, include_url=False, include_context=False):
        field = "_".join(str(part) for part in item["loc"]).upper()
        lines.append(f"FLEET_AGENT_{field}: {item['msg']}")
    return lines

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

MongoDB URLs (ADR-0019) are parsed with pymongo's own parser (pymongo 4.20.3,
`pymongo/synchronous/uri_parser.py`, `parse_uri`), which does no network I/O for `mongodb://`.
`mongodb+srv://` is refused: it would ask DNS which hosts and options to use. `MongoAdminSettings`
is read ONLY by `mongo/apply.py` (the seed command), like `DbAdminSettings`.

In-cluster mode (`FLEET_AGENT_IN_CLUSTER=true`, ADR-0021 code change 1, OFF by default, the same
rule as the simulator's `SIM_IN_CLUSTER`, `robofleet_simulator/config.py`). Outside a cluster the
agent binds 127.0.0.1 and sends bearer tokens (backend URL) and the MongoDB reader password (MCP
URL) in clear text only to the loopback. In a Kubernetes pod that is impossible: the Gateway and
the backend are other pods. With the flag on, and only when `KUBERNETES_SERVICE_HOST` is set (the
kubelet sets it in every container; this class reads it, as the one variable without the
`FLEET_AGENT_` prefix), the agent binds 0.0.0.0 and plain http / no TLS is ALSO accepted for a
Service's ABSOLUTE name, exactly `<service>.<namespace>.svc.cluster.local.` with ONE trailing dot
(see the simulator's module for why the dot: no search-list expansion). No IP address, no short or
relative name, no other cluster domain. In the cluster, NetworkPolicies, not the loopback, are the
intended control (ADR-0021 decision 7; `infrastructure/helm/README.md` says whether the local
cluster enforces them).
"""

import ipaddress
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qs, urlsplit

from psycopg import ProgrammingError
from psycopg.conninfo import conninfo_to_dict
from pydantic import Field, SecretStr, ValidationError, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from pymongo.errors import ConfigurationError, InvalidURI
from pymongo.synchronous.uri_parser import parse_uri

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
# The INSERT-only login role of approved maintenance work orders (ADR-0020, `db/writer_role.py`).
# The work-order URL must name it: it may add a row to one table and do nothing else.
WRITER_ROLE = "fleet_agent_work_order_writer"
MIN_READER_PASSWORD_CHARS = 12
# The reader password published in `.env.example`. Anyone can read it, so the migration command
# refuses to give it to the role unless FLEET_AGENT_ALLOW_DEV_SECRETS=true says "dev machine".
# Not a secret: the very value this check exists to refuse.
PUBLISHED_DEV_READER_PASSWORD = "fleet-agent-reader-dev-only"  # noqa: S105
PUBLISHED_DEV_WRITER_PASSWORD = "fleet-agent-writer-dev-only"  # noqa: S105  (same rule)
# Where the conversation memory's files live (ADR-0019), relative to the working directory.
DEFAULT_MEMORY_DIR = ".fleet-agent-memory"
# The MongoDB user the MCP server logs in as (ADR-0019): role `read` on the `fleet_agent` database
# only, created in that database by `mongo/apply.py`. The MCP URL must name it.
MONGO_READER_USER = "fleet_agent_mcp_reader"
MONGO_DATABASE = "fleet_agent"
# The Mongo reader password published in `.env.example`: refused like the others (not a secret).
PUBLISHED_DEV_MONGO_READER_PASSWORD = "fleet-agent-mongo-reader-dev-only"  # noqa: S105
# The compose root password published in `.env.example` (MONGO_INITDB_ROOT_PASSWORD): refused in
# the seed command's admin URL like the others (not a secret).
PUBLISHED_DEV_MONGO_ROOT_PASSWORD = "mongo-dev-only"  # noqa: S105
# Hosts the MCP URL may name without TLS: the password would otherwise cross a network in clear.
LOOPBACK_HOSTS = ("127.0.0.1", "::1")
# Keys that make libpq read settings from somewhere else (a service file, a password file) or
# change the session (`options`): refused wherever they come from.
REFUSED_CONNINFO_KEYS = ("service", "servicefile", "passfile", "options")
# Keys that must not come from the query string, because they would override the user info and
# host the checks below look at (`?user=robofleet` wins over `fleet_agent_reader@`).
REFUSED_QUERY_KEYS = ("user", "password", "host", "hostaddr")
# MongoDB URL options that turn TLS checks off: with them `tls=true` would no longer protect the
# reader password (any certificate, any host name). Refused whatever the host.
INSECURE_MONGO_TLS_OPTIONS = (
    "tlsInsecure",
    "tlsAllowInvalidCertificates",
    "tlsAllowInvalidHostnames",
)
# The bind addresses (`main.py`): the loopback by default, every interface of the pod in the
# in-cluster mode only (a pod's 0.0.0.0 is its own network namespace, not the node's).
LOOPBACK_BIND_HOST = "127.0.0.1"
IN_CLUSTER_BIND_HOST = "0.0.0.0"  # noqa: S104 - in-cluster mode only, see the module docstring
# In-cluster mode: a Kubernetes Service's absolute name, `<service>.<namespace>.svc.cluster.local.`
# (two RFC 1123 labels, the fixed suffix, one trailing dot); the same pattern as the simulator.
_DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_IN_CLUSTER_SERVICE_HOST = re.compile(rf"{_DNS_LABEL}\.{_DNS_LABEL}\.svc\.cluster\.local\.")
# Set by the kubelet in every container (even with enableServiceLinks: false): its absence means
# the process is not in a pod, where `.local` names may be answered by mDNS or LLMNR on a LAN.
KUBERNETES_ENV = "KUBERNETES_SERVICE_HOST"


# Shared by the three settings classes. `hide_input_in_errors`: a ValidationError's text would
# otherwise quote the input (a connection URL, a password); pydantic only shortens long values.
SETTINGS_CONFIG = SettingsConfigDict(
    env_prefix="FLEET_AGENT_",
    env_ignore_empty=True,
    extra="ignore",
    frozen=True,
    hide_input_in_errors=True,
)


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_in_cluster_service_host(host: str) -> bool:
    """True for `<service>.<namespace>.svc.cluster.local.` only, with its one trailing dot
    (case-insensitive: DNS names are). ASCII is checked BEFORE lowercasing: `str.lower()` folds
    some non-ASCII letters into ASCII ones (the Kelvin sign U+212A becomes `k`), so a name that is
    not the Service's would otherwise pass."""
    return host.isascii() and _IN_CLUSTER_SERVICE_HOST.fullmatch(host.lower()) is not None


class FleetAgentSettings(BaseSettings):
    model_config = SETTINGS_CONFIG

    # --- In-cluster mode (ADR-0021) -------------------------------------------------------------
    # Declared FIRST: pydantic validates fields in order, so the validators of `in_cluster`, the
    # backend URL and the MongoDB URL can read them from `info.data`. The kubelet's variable has no
    # FLEET_AGENT_ prefix: the alias reads it as it is. Not a switch: only a sign of being in a pod.
    kubernetes_service_host: str | None = Field(default=None, validation_alias=KUBERNETES_ENV)
    in_cluster: bool = False

    # --- HTTP --------------------------------------------------------------------------------
    port: int = Field(default=8100, ge=1, le=65_535)  # 127.0.0.1, or 0.0.0.0 in-cluster only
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
    # The maintenance copilot (ADR-0020): where an APPROVED work order is inserted. The URL must
    # log in as the INSERT-only role `fleet_agent_work_order_writer`. Unset: the agent cannot
    # propose maintenance (the tool is not offered). SecretStr: it holds a password.
    work_order_database_url: SecretStr | None = None
    kafka_bootstrap_servers: str = DEFAULT_KAFKA_BOOTSTRAP

    # --- Server-side conversation memory (ADR-0019) -------------------------------------------
    # On: the agent remembers each user's conversation in files under `memory_dir` (Strands
    # `LocalFileStorage`) and IGNORES the history the client sends. Off: the client history is
    # used, as before the memory existed.
    memory_enabled: bool = True
    memory_dir: str = Field(default=DEFAULT_MEMORY_DIR, min_length=1)

    # --- MongoDB through the official MongoDB MCP server (ADR-0019) ------------------------------
    # Set: the agent starts `mongodb-mcp-server` (stdio, read-only) and gets two document tools.
    # Unset: no MongoDB tools. Must log in as `fleet_agent_mcp_reader`. SecretStr: a password.
    mongo_mcp_url: SecretStr | None = None

    @field_validator("in_cluster", mode="before")
    @classmethod
    def _strict_in_cluster(cls, value: object, info: ValidationInfo) -> bool:
        """`true` or `false` (case-insensitive) only: pydantic's bool would also take 1, yes, on.
        A typo must not hide which rule applies. `true` outside a pod is refused."""
        if isinstance(value, bool):
            flag = value
        elif isinstance(value, str) and value.strip().lower() in ("true", "false"):
            flag = value.strip().lower() == "true"
        else:
            raise ValueError("must be true or false")
        if flag and not (info.data.get("kubernetes_service_host") or "").strip():
            raise ValueError(f"is true outside a Kubernetes pod ({KUBERNETES_ENV} is not set)")
        return flag

    @property
    def bind_host(self) -> str:
        """Where uvicorn listens: 127.0.0.1, or 0.0.0.0 in the in-cluster mode only."""
        return IN_CLUSTER_BIND_HOST if self.in_cluster else LOOPBACK_BIND_HOST

    @field_validator("bedrock_model_id")
    @classmethod
    def _known_model(cls, value: str) -> str:
        if value not in ALLOWED_MODEL_IDS:
            raise ValueError(f"must be one of {', '.join(ALLOWED_MODEL_IDS)}")
        return value

    @field_validator("backend_url")
    @classmethod
    def _backend_origin(cls, value: str, info: ValidationInfo) -> str:
        # Checked on the RAW value: urlsplit lowercases the host, and `str.lower()` folds some
        # non-ASCII letters into ASCII (the Kelvin sign U+212A becomes `k`), so a check on
        # `.hostname` would see a Service name that is not the one the client will resolve.
        if not value.isascii():
            raise ValueError("must be ASCII (write an international host name in its xn-- form)")
        try:
            parts = urlsplit(value)
            port = parts.port  # raises ValueError when it is not a number or above 65535
        except ValueError:
            raise ValueError("must be an http:// or https:// origin with a valid port") from None
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("must be an http:// or https:// origin with a host")
        if port is not None and not 1 <= port <= 65_535:
            raise ValueError("must have a port between 1 and 65535")
        if parts.username or parts.password:
            raise ValueError("must not contain credentials")
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            raise ValueError("must be an origin only (no path, query or fragment)")
        if parts.hostname == "localhost":
            # Windows resolves localhost to ::1 first, and the backend binds 127.0.0.1 (ADR-0013).
            raise ValueError("use 127.0.0.1, not localhost")
        # The callers' bearer tokens travel on this link: plain http only on the loopback, or in
        # the in-cluster mode to a Service's absolute name.
        in_cluster = info.data.get("in_cluster") is True
        plain_http_allowed = _is_loopback(parts.hostname) or (
            in_cluster and is_in_cluster_service_host(parts.hostname)
        )
        if parts.scheme == "http" and not plain_http_allowed:
            if in_cluster:
                raise ValueError(
                    "plain http is allowed only for 127.0.0.1, ::1 or "
                    "<service>.<namespace>.svc.cluster.local. (trailing dot); use https"
                )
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

    @field_validator("work_order_database_url")
    @classmethod
    def _writer_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        if postgres_conninfo(value).get("user") != WRITER_ROLE:
            raise ValueError(f"must log in as the insert-only role {WRITER_ROLE}")
        return value

    @field_validator("mongo_mcp_url")
    @classmethod
    def _mongo_reader_url(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        if value is None:
            return None
        parsed = mongo_uri(value)
        if parsed["username"] != MONGO_READER_USER:
            raise ValueError(f"must log in as the read-only user {MONGO_READER_USER}")
        # pymongo's options mapping is case-insensitive.
        insecure = [key for key in INSECURE_MONGO_TLS_OPTIONS if parsed["options"].get(key) is True]
        if insecure:
            raise ValueError(f"must not set {', '.join(insecure)} (TLS checks stay on)")
        if parsed["options"].get("tls") is True:
            return value
        # No TLS: the reader password crosses the link in clear. Every host must be the
        # loopback, or (in-cluster mode only) a Service's absolute name.
        in_cluster = info.data.get("in_cluster") is True
        hosts = [str(host) for host, _port in parsed["nodelist"]]
        if all(
            host in LOOPBACK_HOSTS or (in_cluster and is_in_cluster_service_host(host))
            for host in hosts
        ):
            return value
        if in_cluster:
            raise ValueError(
                "must name 127.0.0.1, ::1 or <service>.<namespace>.svc.cluster.local. "
                "(trailing dot), or set tls=true for another host"
            )
        raise ValueError("must name 127.0.0.1 or ::1, or set tls=true for another host")

    @field_validator("kafka_bootstrap_servers")
    @classmethod
    def _no_localhost(cls, value: str) -> str:
        if "localhost" in value.lower():
            raise ValueError("use 127.0.0.1, not localhost (ADR-0013)")
        return value

    def database_url_value(self) -> str | None:
        return None if self.database_url is None else self.database_url.get_secret_value()

    def work_order_database_url_value(self) -> str | None:
        if self.work_order_database_url is None:
            return None
        return self.work_order_database_url.get_secret_value()

    def mongo_mcp_url_value(self) -> str | None:
        return None if self.mongo_mcp_url is None else self.mongo_mcp_url.get_secret_value()


def mongo_uri(value: SecretStr) -> dict[str, Any]:
    """A `mongodb://` URL as pymongo parses it (`username`, `password`, `nodelist`, `options`),
    after the shared checks.

    Raises ValueError with a fixed message: never the URL or the parser's error text (it can
    quote the URL, password included)."""
    raw = value.get_secret_value()
    # On the RAW value, as for the backend URL: pymongo lowercases the hosts (U+212A becomes `k`).
    if not raw.isascii():
        raise ValueError("must be ASCII (percent-encode other characters)")
    if not raw.startswith("mongodb://"):
        raise ValueError("must be a mongodb:// URL (mongodb+srv:// is not accepted)")
    try:
        parsed = parse_uri(raw)
    except (InvalidURI, ConfigurationError, ValueError):
        raise ValueError("is not a valid MongoDB connection URL") from None
    hosts = [str(host).lower() for host, _port in parsed["nodelist"]]
    if "localhost" in hosts:
        raise ValueError("use 127.0.0.1, not localhost")
    return dict(parsed)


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

    model_config = SETTINGS_CONFIG

    db_admin_url: SecretStr | None = None
    # Declared BEFORE the password: pydantic validates fields in order, so the password's
    # validator can read this flag from `info.data`.
    allow_dev_secrets: bool = False
    db_reader_password: SecretStr | None = None
    # Optional (ADR-0020): set, the command also creates the INSERT-only work-order role.
    db_writer_password: SecretStr | None = None

    @field_validator("db_admin_url")
    @classmethod
    def _admin_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and postgres_conninfo(value).get("user") in (READER_ROLE, WRITER_ROLE):
            raise ValueError("must be the schema owner, not one of the agent's runtime roles")
        return value

    @field_validator("db_reader_password")
    @classmethod
    def _reader_password(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        return check_role_password(value, PUBLISHED_DEV_READER_PASSWORD, info)

    @field_validator("db_writer_password")
    @classmethod
    def _writer_password(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        return check_role_password(value, PUBLISHED_DEV_WRITER_PASSWORD, info)


def check_role_password(
    value: SecretStr | None, published_dev_value: str, info: ValidationInfo
) -> SecretStr | None:
    """At least 12 characters, and not the published example unless the dev flag says so."""
    if value is None:
        return None
    password = value.get_secret_value()
    if len(password) < MIN_READER_PASSWORD_CHARS:
        raise ValueError(f"must be at least {MIN_READER_PASSWORD_CHARS} characters")
    if password == published_dev_value and not info.data.get("allow_dev_secrets"):
        raise ValueError(
            "is the published dev-only example; choose another, or set "
            "FLEET_AGENT_ALLOW_DEV_SECRETS=true on a dev machine"
        )
    return value


class MongoAdminSettings(BaseSettings):
    """What `robofleet-fleet-agent-mongo-db` needs, and ONLY it: an administrator's connection
    and the password to give the MCP reader. The running agent never loads these."""

    model_config = SETTINGS_CONFIG

    allow_dev_secrets: bool = False  # declared FIRST: both validators below read it
    mongo_admin_url: SecretStr | None = None
    mongo_reader_password: SecretStr | None = None

    @field_validator("mongo_admin_url")
    @classmethod
    def _admin_url(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        if value is None:
            return None
        parsed = mongo_uri(value)
        if parsed["username"] in (None, MONGO_READER_USER):
            raise ValueError(f"must name an administrator, not {MONGO_READER_USER}")
        # Same rule as the reader password: the published compose root password only on a dev box.
        if parsed["password"] == PUBLISHED_DEV_MONGO_ROOT_PASSWORD and not info.data.get(
            "allow_dev_secrets"
        ):
            raise ValueError(
                "uses the published dev-only root password; choose another, or set "
                "FLEET_AGENT_ALLOW_DEV_SECRETS=true on a dev machine"
            )
        return value

    @field_validator("mongo_reader_password")
    @classmethod
    def _reader_password(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        return check_role_password(value, PUBLISHED_DEV_MONGO_READER_PASSWORD, info)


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

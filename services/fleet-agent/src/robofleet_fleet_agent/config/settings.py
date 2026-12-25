"""Settings of the running fleet agent, read from environment variables only (`FLEET_AGENT_*`).

The single place where configuration enters the service: every module receives a
`FleetAgentSettings`; nothing else reads `os.environ` (except `main.py`, for the tracing refusal).
`.env.example` documents every variable; an empty value counts as unset.

- pydantic-settings 2.16.4 `BaseSettings`; fields are validated in declaration order, so a
  validator reads earlier fields from `info.data` (the in-cluster flag is declared first).
- URL checks live in `connection_urls.py`, the setup commands' settings in `setup_settings.py`,
  the tracing refusal in `tracing_guard.py`. Rules and reasons: `ARCHITECTURE.md`, "Configuration".
- AWS credentials are NOT settings: boto3 finds them through its standard chain.
"""

from pydantic import Field, SecretStr, ValidationError, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .connection_urls import check_backend_origin, check_mongo_reader_url, postgres_conninfo
from .store_roles import READER_ROLE, WRITER_ROLE

# Owner decision 2026-12-13 (ADR-0017): the cheapest Bedrock models. A new model id is a code
# change (and a cost decision), not an environment tweak, so the allowed ids are listed here.
NOVA_LITE = "us.amazon.nova-lite-v1:0"
NOVA_MICRO = "us.amazon.nova-micro-v1:0"
ALLOWED_MODEL_IDS = (NOVA_LITE, NOVA_MICRO)

DEFAULT_BACKEND_URL = "http://127.0.0.1:3000"
DEFAULT_KAFKA_BOOTSTRAP = "127.0.0.1:9092"
# Where the conversation memory's files live (ADR-0019), relative to the working directory.
DEFAULT_MEMORY_DIR = ".fleet-agent-memory"
# The bind addresses (`main.py`): the loopback by default, every interface of the pod in the
# in-cluster mode only (a pod's 0.0.0.0 is its own network namespace, not the node's).
LOOPBACK_BIND_HOST = "127.0.0.1"
IN_CLUSTER_BIND_HOST = "0.0.0.0"  # noqa: S104 - in-cluster mode only, see ARCHITECTURE.md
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
    # The agent's own schema `fleet_agent` (its single writer is `postgres_setup/apply.py`). The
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
    # Set: the agent starts `mongodb-mcp-server` (stdio, read-only) and gets three document tools.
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
        return check_backend_origin(value, in_cluster=info.data.get("in_cluster") is True)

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
        return check_mongo_reader_url(value, in_cluster=info.data.get("in_cluster") is True)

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


def describe_errors(error: ValidationError) -> list[str]:
    """One line per invalid variable, naming it, without echoing its value (it may be secret)."""
    lines = []
    for item in error.errors(include_input=False, include_url=False, include_context=False):
        field = "_".join(str(part) for part in item["loc"]).upper()
        lines.append(f"FLEET_AGENT_{field}: {item['msg']}")
    return lines

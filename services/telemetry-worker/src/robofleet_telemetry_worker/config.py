"""Worker configuration, from environment variables only (`.env.example` documents each one).

Run with `uv run --env-file .env robofleet-telemetry-worker`: uv loads the file, so the worker reads
only the process environment (no dotenv file of its own). An empty value counts as unset.
"""

import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationError, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from pymongo.errors import ConfigurationError, InvalidURI
from pymongo.synchronous.uri_parser import parse_uri

TELEMETRY_TOPIC = "robot.telemetry.v1"  # the topic the worker consumes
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
    # Phase 2 step H3: how long a `dedupe:v1:{robot_id}:{event_id}` mark lives. Lower bound 300 s:
    # a redelivery after a rebalance comes within max.poll.interval.ms (300 s) of the first
    # delivery, so a shorter TTL would miss the common case. A halt followed by a restart (or a
    # CrashLoopBackOff) can redeliver later than 300 s: that only costs duplicate documents, never
    # a lost one (the mark is set after the insert). Upper bound 3600 s: at the simulator's 15
    # events/s that is 54,000 keys; one mark measured about 185 bytes (used_memory growth over
    # 10,000 marks with their digest and TTL, redis 8.12; MEMORY USAGE says 123), so about 10 MB:
    # well inside
    # Redis' 128 MB noeviction limit, with room for a tenfold rate. A full Redis answers OOM,
    # which is retried and then halts the worker: it never drops events.
    telemetry_dedupe_ttl_s: int = Field(default=900, ge=300, le=3_600)
    # Phase 2 step H4: where invalid and store-rejected records go (decision D4: never an outage).
    # The topic must exist (auto-creation is off): the worker checks it at startup (exit 1).
    # It must be a `dlq.` topic (security review N4): never the input topic (dead letters sent
    # back to it would loop for ever) nor any other business topic.
    telemetry_dlq_topic: str = Field(
        default="dlq.telemetry-ingest", max_length=249, pattern=r"^dlq\.[A-Za-z0-9._-]+$"
    )
    # Phase 2 step H5 (decision D5, ADR-0022): a robot is STALE once the event-time watermark is
    # this many seconds past its last heartbeat, OFFLINE at the second threshold (stale < offline).
    # Lower bound 2 s: the simulator heartbeats at 1 Hz, so 1 s would flag a robot between two
    # heartbeats. Upper bounds: 5 min and 1 h, past any sensible operator view of "silent".
    liveness_stale_after_s: int = Field(default=3, ge=2, le=300)
    liveness_offline_after_s: int = Field(default=10, ge=3, le=3_600)
    # The wall-clock fallback for "every robot went silent" (the watermark stops): once the
    # consumer is caught up and the watermark has stood still this long, the elapsed monotonic
    # time is added to it. 0: at once (a stopped simulator turns its fleet STALE then OFFLINE in
    # 3 s and 10 s). Set it long when a fast `--real-time-factor 0` run should stay ONLINE.
    liveness_fallback_after_s: int = Field(default=0, ge=0, le=3_600)

    @field_validator("liveness_offline_after_s")
    @classmethod
    def _offline_after_stale(cls, value: int, info: ValidationInfo) -> int:
        stale = info.data.get("liveness_stale_after_s")  # absent when it failed its own check
        if isinstance(stale, int) and value <= stale:
            raise ValueError("must be greater than LIVENESS_STALE_AFTER_S")
        return value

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

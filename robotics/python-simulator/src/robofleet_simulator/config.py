"""Kafka-mode configuration, from environment variables only (`.env.example` documents them).

Run with `uv run --env-file .env robofleet-sim ... --sink kafka`: uv loads the file, so the
simulator itself needs no dotenv dependency.
"""

from collections.abc import Mapping
from dataclasses import dataclass

import httpx

from .logs import get_logger
from .registration import ApiCredentials

DEFAULT_API_BASE_URL = "http://127.0.0.1:3000"
DEFAULT_API_EMAIL = "simulator@robofleet.local"
# 127.0.0.1, never localhost: on Windows localhost resolves to ::1 first (ADR-0013).
DEFAULT_KAFKA_BOOTSTRAP_SERVERS = "127.0.0.1:9092"
# Plain http is allowed only to these hosts (httpx lowercases the host and strips IPv6 brackets).
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

_log = get_logger("config")


class ConfigError(Exception):
    """A required variable is missing or invalid. The message names the variable."""


def _get(env: Mapping[str, str], name: str, default: str) -> str:
    """An empty or blank value counts as unset (a `.env` line `NAME=` should not mean "")."""
    value = env.get(name, "").strip()
    return value or default


def _parse_base_url(raw: str) -> str:
    """SIM_API_BASE_URL must be a plain origin (scheme://host[:port]) where the service-account
    password may go: no userinfo (`http://127.0.0.1:3000@other-host` targets other-host), no path,
    query or fragment, and https unless the host is the loopback. Error messages never echo the raw
    value, which may hold credentials."""
    try:
        url = httpx.URL(raw)
    except httpx.InvalidURL as error:
        raise ConfigError("SIM_API_BASE_URL is not a valid URL") from error
    if url.scheme not in ("http", "https") or not url.host:
        raise ConfigError("SIM_API_BASE_URL must be an absolute http(s) URL")
    if url.userinfo:
        raise ConfigError("SIM_API_BASE_URL must not contain credentials (user:password@)")
    if url.path not in ("", "/") or url.query or url.fragment:
        raise ConfigError("SIM_API_BASE_URL must be an origin only (no path, query or fragment)")
    if url.scheme == "http" and url.host not in _LOOPBACK_HOSTS:
        raise ConfigError(
            f"SIM_API_BASE_URL must use https for a non-loopback host ({url.host}): the service "
            "account password would cross the network in clear text"
        )
    return str(url.copy_with(path="/")).rstrip("/")


@dataclass(frozen=True)
class KafkaModeConfig:
    api_base_url: str
    credentials: ApiCredentials  # its repr hides the password
    bootstrap_servers: str

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "KafkaModeConfig":
        password = env.get("SIM_API_PASSWORD", "")
        if not password.strip():
            raise ConfigError(
                "SIM_API_PASSWORD is required with --sink kafka "
                "(the simulator service account password; see .env.example)"
            )
        base_url = _parse_base_url(_get(env, "SIM_API_BASE_URL", DEFAULT_API_BASE_URL))
        bootstrap = _get(env, "KAFKA_BOOTSTRAP_SERVERS", DEFAULT_KAFKA_BOOTSTRAP_SERVERS)
        if "localhost" in bootstrap:
            _log.warning(
                "KAFKA_BOOTSTRAP_SERVERS uses localhost; prefer 127.0.0.1 (ADR-0013)",
                extra={"fields": {"bootstrap_servers": bootstrap}},
            )
        return cls(
            api_base_url=base_url,
            credentials=ApiCredentials(
                email=_get(env, "SIM_API_EMAIL", DEFAULT_API_EMAIL), password=password
            ),
            bootstrap_servers=bootstrap,
        )

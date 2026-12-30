"""Kafka-mode configuration, from environment variables only (`.env.example` documents them).

Run with `uv run --env-file .env robofleet-sim ... --sink kafka`: uv loads the file, so the
simulator itself needs no dotenv dependency.
"""

import re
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
# In-cluster mode (SIM_IN_CLUSTER=true, ADR-0021, off by default, refused unless the process runs
# in a Kubernetes pod): plain http is ALSO allowed to a Kubernetes Service's ABSOLUTE name, exactly
# `<service>.<namespace>.svc.cluster.local.` (two RFC 1123 labels, the fixed suffix, ONE trailing
# dot). The trailing dot is required: without it the name has 4 dots, under the pods' default
# `ndots:5`, so the resolver first tries it with each search-list suffix appended, including any
# search domain the node inherited from its host, and a wildcard record there would receive the
# plain-text login. An absolute name is looked up as it is, once. Nothing else: no IP address (a
# ClusterIP or a pod IP can be any address, outside the cluster included), no short or relative
# name, no other cluster domain. Inside the cluster the traffic stays on the pod network;
# NetworkPolicies, not the loopback rule, are the control there (ADR-0021 decision 7, step K6).
_DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_IN_CLUSTER_SERVICE_HOST = re.compile(rf"{_DNS_LABEL}\.{_DNS_LABEL}\.svc\.cluster\.local\.")
# Set by the kubelet in every container (even with enableServiceLinks: false): its absence means
# the process is not in a pod, where `.local` names may be answered by mDNS or LLMNR on a LAN.
_KUBERNETES_ENV = "KUBERNETES_SERVICE_HOST"
_TRUE_VALUES = frozenset({"true"})
_FALSE_VALUES = frozenset({"false", ""})

_log = get_logger("config")


class ConfigError(Exception):
    """A required variable is missing or invalid. The message names the variable."""


def _get(env: Mapping[str, str], name: str, default: str) -> str:
    """An empty or blank value counts as unset (a `.env` line `NAME=` should not mean "")."""
    value = env.get(name, "").strip()
    return value or default


def _parse_in_cluster(env: Mapping[str, str]) -> bool:
    """SIM_IN_CLUSTER: `true` or `false` (case-insensitive); unset or empty means false. Any other
    value is an error rather than a silent `false`, so a typo cannot hide which rule applies."""
    value = env.get("SIM_IN_CLUSTER", "").strip().lower()
    if value in _TRUE_VALUES:
        if not env.get(_KUBERNETES_ENV, "").strip():
            raise ConfigError(
                f"SIM_IN_CLUSTER=true outside a Kubernetes pod ({_KUBERNETES_ENV} is not set)"
            )
        return True
    if value in _FALSE_VALUES:
        return False
    raise ConfigError("SIM_IN_CLUSTER must be true or false")


def is_in_cluster_service_host(host: str) -> bool:
    """True for `<service>.<namespace>.svc.cluster.local.` only, with its one trailing dot
    (host already lowercased)."""
    return _IN_CLUSTER_SERVICE_HOST.fullmatch(host) is not None


def _parse_base_url(raw: str, *, in_cluster: bool = False) -> str:
    """SIM_API_BASE_URL must be a plain origin (scheme://host[:port]) where the service-account
    password may go: no userinfo (`http://127.0.0.1:3000@other-host` targets other-host), no path,
    query or fragment, and https unless the host is the loopback or, in in-cluster mode only, a
    Kubernetes Service name. Error messages never echo the raw value, which may hold
    credentials."""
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
    if url.port is not None and not 1 <= url.port <= 65_535:
        raise ConfigError("SIM_API_BASE_URL has a port outside 1-65535")
    plain_http_allowed = url.host in _LOOPBACK_HOSTS or (
        in_cluster and is_in_cluster_service_host(url.host)
    )
    if url.scheme == "http" and not plain_http_allowed:
        allowed = (
            "a loopback host or <service>.<namespace>.svc.cluster.local. (trailing dot)"
            if in_cluster
            else "a loopback host"
        )
        raise ConfigError(
            f"SIM_API_BASE_URL must use https for a host other than {allowed} ({url.host}): the "
            "service account password would cross the network in clear text"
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
        in_cluster = _parse_in_cluster(env)
        base_url = _parse_base_url(
            _get(env, "SIM_API_BASE_URL", DEFAULT_API_BASE_URL), in_cluster=in_cluster
        )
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

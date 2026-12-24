"""Checks of the connection URLs the settings accept: backend origin, PostgreSQL, MongoDB.

Each check reads a URL the way the client library will, and raises `ValueError` with a FIXED
message (never the URL: it may hold a password). `settings.py` and `setup_settings.py` call them
from their validators. Why each rule exists: `ARCHITECTURE.md`, "Configuration".

- PostgreSQL: parsed by libpq itself through psycopg's `conninfo_to_dict` (psycopg 3.3.10,
  `psycopg/conninfo.py`), so `?user=` or `service=` cannot hide the effective user.
- MongoDB: parsed by pymongo's `parse_uri` (pymongo 4.20.3, `pymongo/synchronous/uri_parser.py`,
  no network I/O for `mongodb://`); `mongodb+srv://` is refused (it asks DNS for options).
- Plain http / no TLS: only to the loopback, or in-cluster mode to a Service's absolute name.
"""

import ipaddress
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from psycopg import ProgrammingError
from psycopg.conninfo import conninfo_to_dict
from pydantic import SecretStr
from pymongo.errors import ConfigurationError, InvalidURI
from pymongo.synchronous.uri_parser import parse_uri

from .store_roles import MONGO_READER_USER

# Hosts the MCP URL may name without TLS: the password would otherwise cross a network in clear.
LOOPBACK_HOSTS = ("127.0.0.1", "::1")
# Keys that make libpq read settings from somewhere else (a service file, a password file) or
# change the session (`options`): refused wherever they come from.
REFUSED_CONNINFO_KEYS = ("service", "servicefile", "passfile", "options")
# Keys that must not come from the query string, because they would override the user info and
# host the checks look at (`?user=robofleet` wins over `fleet_agent_reader@`).
REFUSED_QUERY_KEYS = ("user", "password", "host", "hostaddr")
# MongoDB URL options that turn TLS checks off: with them `tls=true` would no longer protect the
# reader password (any certificate, any host name). Refused whatever the host.
INSECURE_MONGO_TLS_OPTIONS = (
    "tlsInsecure",
    "tlsAllowInvalidCertificates",
    "tlsAllowInvalidHostnames",
)
# In-cluster mode: a Kubernetes Service's absolute name, `<service>.<namespace>.svc.cluster.local.`
# (two RFC 1123 labels, the fixed suffix, one trailing dot); the same pattern as the simulator.
_DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_IN_CLUSTER_SERVICE_HOST = re.compile(rf"{_DNS_LABEL}\.{_DNS_LABEL}\.svc\.cluster\.local\.")


def is_loopback(host: str) -> bool:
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


def check_backend_origin(value: str, *, in_cluster: bool) -> str:
    """The backend URL as a bare `scheme://host[:port]` origin, or ValueError."""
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
    plain_http_allowed = is_loopback(parts.hostname) or (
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


def check_mongo_reader_url(value: SecretStr, *, in_cluster: bool) -> SecretStr:
    """The MCP server's URL: the read-only user, TLS checks on, no clear text off the loopback."""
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

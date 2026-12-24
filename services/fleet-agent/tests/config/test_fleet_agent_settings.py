"""Settings: defaults, validation, and the tracing refusal list."""

import pytest
from pydantic import ValidationError

from robofleet_fleet_agent.config.settings import (
    IN_CLUSTER_BIND_HOST,
    NOVA_LITE,
    NOVA_MICRO,
    FleetAgentSettings,
    describe_errors,
)
from robofleet_fleet_agent.config.setup_settings import (
    PUBLISHED_DEV_READER_PASSWORD,
    PUBLISHED_DEV_WRITER_PASSWORD,
    DbAdminSettings,
)
from robofleet_fleet_agent.config.tracing_guard import enabled_tracing_variables


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for name in list(os.environ):
        if name.startswith("FLEET_AGENT_"):
            monkeypatch.delenv(name)


def test_defaults() -> None:
    settings = FleetAgentSettings()
    assert settings.port == 8100
    assert settings.backend_url == "http://127.0.0.1:3000"
    assert settings.bedrock_model_id == NOVA_LITE
    assert settings.aws_region == "us-east-1"
    assert settings.database_url is None
    assert settings.preauth_per_minute == 120
    assert settings.kafka_bootstrap_servers == "127.0.0.1:9092"


def test_nova_micro_is_allowed_and_other_models_are_not(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLEET_AGENT_BEDROCK_MODEL_ID", NOVA_MICRO)
    assert FleetAgentSettings().bedrock_model_id == NOVA_MICRO
    monkeypatch.setenv("FLEET_AGENT_BEDROCK_MODEL_ID", "us.anthropic.claude-opus-4-1-v1:0")
    with pytest.raises(ValidationError):
        FleetAgentSettings()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("FLEET_AGENT_BACKEND_URL", "http://localhost:3000"),
        ("FLEET_AGENT_BACKEND_URL", "http://10.0.0.5:3000"),
        ("FLEET_AGENT_BACKEND_URL", "http://user:pw@127.0.0.1:3000"),
        ("FLEET_AGENT_BACKEND_URL", "http://127.0.0.1:3000/api"),
        ("FLEET_AGENT_KAFKA_BOOTSTRAP_SERVERS", "localhost:9092"),
        ("FLEET_AGENT_DATABASE_URL", "postgresql://fleet_agent_reader:pw@localhost:5432/db"),
        ("FLEET_AGENT_DATABASE_URL", "mysql://fleet_agent_reader:pw@127.0.0.1/db"),
        # The runtime must never log in as the owner (the compose superuser) or another role.
        ("FLEET_AGENT_DATABASE_URL", "postgresql://robofleet:pw@127.0.0.1:5432/robofleet"),
        ("FLEET_AGENT_PREAUTH_PER_MINUTE", "0"),
        ("FLEET_AGENT_PORT", "0"),
        ("FLEET_AGENT_AWS_REGION", "mars"),
    ],
)
def test_invalid_values_are_refused(monkeypatch: pytest.MonkeyPatch, name: str, value: str) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        FleetAgentSettings()


def test_errors_name_the_variable_never_its_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLEET_AGENT_DATABASE_URL", "mysql://user:hunter2-secret@127.0.0.1/db")
    with pytest.raises(ValidationError) as caught:
        FleetAgentSettings()
    lines = describe_errors(caught.value)
    assert any(line.startswith("FLEET_AGENT_DATABASE_URL:") for line in lines)
    assert "hunter2-secret" not in " ".join(lines)


def test_the_database_url_is_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "postgresql://fleet_agent_reader:hunter2@127.0.0.1:5432/db"
    monkeypatch.setenv("FLEET_AGENT_DATABASE_URL", url)
    settings = FleetAgentSettings()
    assert "hunter2" not in repr(settings)
    assert settings.database_url_value() == url


def test_the_service_settings_never_hold_the_admin_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLEET_AGENT_DB_ADMIN_URL", "postgresql://robofleet:owner-pw@127.0.0.1/db")
    monkeypatch.setenv("FLEET_AGENT_DB_READER_PASSWORD", "reader-password-123")
    settings = FleetAgentSettings()
    assert "owner-pw" not in repr(settings.model_dump())
    assert "reader-password-123" not in repr(settings.model_dump())


def test_admin_settings_read_the_two_migration_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLEET_AGENT_DB_ADMIN_URL", "postgresql://robofleet:owner-pw@127.0.0.1/db")
    monkeypatch.setenv("FLEET_AGENT_DB_READER_PASSWORD", "reader-password-123")
    settings = DbAdminSettings()
    assert settings.db_admin_url is not None
    assert settings.db_reader_password is not None
    assert "owner-pw" not in repr(settings)
    assert "reader-password-123" not in repr(settings)


@pytest.mark.parametrize(
    ("name", "value", "secret"),
    [
        ("FLEET_AGENT_DB_READER_PASSWORD", "short-pw-11", "short-pw-11"),
        (
            "FLEET_AGENT_DB_ADMIN_URL",
            "postgresql://fleet_agent_reader:sekrit@127.0.0.1/db",
            "sekrit",
        ),
        ("FLEET_AGENT_DB_ADMIN_URL", "postgresql://robofleet:sekrit@localhost/db", "sekrit"),
    ],
)
def test_admin_settings_refuse_bad_values_without_echoing_them(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, secret: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError) as caught:
        DbAdminSettings()
    lines = describe_errors(caught.value)
    assert any(line.startswith(f"{name}:") for line in lines)
    assert secret not in " ".join(lines)


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({}, []),
        ({"LANGSMITH_TRACING": "false", "OTEL_TRACES_EXPORTER": "none"}, []),
        ({"LANGSMITH_TRACING": "true"}, ["LANGSMITH_TRACING"]),
        ({"OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:4318"}, ["OTEL_EXPORTER_OTLP_ENDPOINT"]),
        ({"LANGFUSE_BASE_URL": "https://cloud.langfuse.com"}, ["LANGFUSE_BASE_URL"]),
    ],
)
def test_tracing_variables_that_would_export(environ: dict[str, str], expected: list[str]) -> None:
    assert enabled_tracing_variables(environ) == expected


# --- LOW-A: the URL is checked as libpq reads it, not as it looks ------------------------------

READER = "postgresql://fleet_agent_reader:reader-sekrit@127.0.0.1:5432/robofleet"


@pytest.mark.parametrize(
    "url",
    [
        # libpq lets query parameters override the user info: `?user=` would log in as the owner.
        READER + "?user=robofleet&password=owner-sekrit",
        READER + "?user=robofleet",
        READER + "?password=reader-sekrit",
        # Settings from elsewhere, or a changed session.
        READER + "?service=prod",
        READER + "?passfile=/tmp/pgpass",
        READER + "?options=-c%20default_transaction_read_only%3Doff",
        READER + "?servicefile=/tmp/pg_service.conf",
        # A host in the query overrides the one the localhost check looked at.
        READER + "?host=localhost",
        READER + "?hostaddr=127.0.0.1",
        # No user at all: libpq would fall back to PGUSER or the OS user.
        "postgresql://127.0.0.1:5432/robofleet",
        # Not a URL libpq accepts.
        READER + "?bogus=1",
        # F4: urlsplit calls what follows `#` a fragment, so its query-key check sees nothing.
        READER + "#?user=robofleet",
        READER + "#?user=robofleet&password=owner-sekrit",
        "postgresql://fleet_agent_reader:reader#sekrit@127.0.0.1:5432/robofleet",
        # F4: the localhost check is case-insensitive and reads libpq's host.
        "postgresql://fleet_agent_reader:reader-sekrit@LocalHost:5432/robofleet",
        "postgresql://fleet_agent_reader:reader-sekrit@127.0.0.1,LOCALHOST:5432/robofleet",
        # F4: no host for libpq (it would use its default socket).
        "postgresql://fleet_agent_reader:reader-sekrit@/robofleet",
        "postgresql://fleet_agent_reader:reader-sekrit@:5432/robofleet",
    ],
)
def test_the_runtime_url_is_checked_as_libpq_reads_it(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("FLEET_AGENT_DATABASE_URL", url)
    with pytest.raises(ValidationError) as caught:
        FleetAgentSettings()
    lines = " ".join(describe_errors(caught.value))
    assert lines.startswith("FLEET_AGENT_DATABASE_URL:")
    assert "sekrit" not in lines


def test_the_reader_url_with_harmless_parameters_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FLEET_AGENT_DATABASE_URL", READER + "?sslmode=prefer&application_name=a")
    assert FleetAgentSettings().database_url is not None


def test_a_hash_in_the_password_is_accepted_percent_encoded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "postgresql://fleet_agent_reader:reader%23sekrit@127.0.0.1:5432/robofleet"
    monkeypatch.setenv("FLEET_AGENT_DATABASE_URL", url)
    assert FleetAgentSettings().database_url is not None


def test_a_hash_is_refused_with_a_fixed_message(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLEET_AGENT_DATABASE_URL", READER + "#?user=robofleet")
    with pytest.raises(ValidationError) as caught:
        FleetAgentSettings()
    lines = " ".join(describe_errors(caught.value))
    assert "must not contain '#'" in lines
    assert "robofleet" not in lines.replace("FLEET_AGENT_DATABASE_URL", "")


def test_a_malformed_url_never_echoes_libpq_s_message(monkeypatch: pytest.MonkeyPatch) -> None:
    # libpq's own parse error for this one quotes the whole URI, password included.
    monkeypatch.setenv(
        "FLEET_AGENT_DATABASE_URL", "postgresql://fleet_agent_reader:sekrit@[::1/robofleet"
    )
    with pytest.raises(ValidationError) as caught:
        FleetAgentSettings()
    lines = " ".join(describe_errors(caught.value))
    assert "sekrit" not in lines
    assert "valid PostgreSQL connection URL" in lines
    # libpq's message is not chained either (main.py and postgres_setup/apply.py print
    # describe_errors only).
    error = caught.value.errors()[0]["ctx"]["error"]
    assert error.__cause__ is None
    assert error.__suppress_context__


@pytest.mark.parametrize(
    "url",
    [
        # The reverse check (the owner must not be the reader) sees the effective user too.
        "postgresql://robofleet:owner-sekrit@127.0.0.1/robofleet?user=fleet_agent_reader",
        "postgresql://robofleet:owner-sekrit@127.0.0.1/robofleet?service=prod",
        "postgresql://robofleet:owner-sekrit@127.0.0.1/robofleet?options=-c%20role%3Dx",
        "postgresql://127.0.0.1/robofleet",
        "postgresql://robofleet:owner-sekrit@127.0.0.1/robofleet#?user=fleet_agent_reader",
        "postgresql://robofleet:owner-sekrit@LOCALHOST/robofleet",
    ],
)
def test_the_admin_url_is_checked_as_libpq_reads_it(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("FLEET_AGENT_DB_ADMIN_URL", url)
    with pytest.raises(ValidationError) as caught:
        DbAdminSettings()
    lines = " ".join(describe_errors(caught.value))
    assert lines.startswith("FLEET_AGENT_DB_ADMIN_URL:")
    assert "sekrit" not in lines


# --- the published dev-only reader password --------------------------------------------------


def test_the_published_dev_password_is_refused_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLEET_AGENT_DB_READER_PASSWORD", PUBLISHED_DEV_READER_PASSWORD)
    with pytest.raises(ValidationError) as caught:
        DbAdminSettings()
    lines = describe_errors(caught.value)
    assert lines == [
        "FLEET_AGENT_DB_READER_PASSWORD: Value error, is the published dev-only example; choose "
        "another, or set FLEET_AGENT_ALLOW_DEV_SECRETS=true on a dev machine"
    ]


@pytest.mark.parametrize("flag", ["false", "0", "no"])
def test_only_an_explicit_true_flag_allows_it(monkeypatch: pytest.MonkeyPatch, flag: str) -> None:
    monkeypatch.setenv("FLEET_AGENT_ALLOW_DEV_SECRETS", flag)
    monkeypatch.setenv("FLEET_AGENT_DB_READER_PASSWORD", PUBLISHED_DEV_READER_PASSWORD)
    with pytest.raises(ValidationError):
        DbAdminSettings()


def test_the_flag_allows_the_dev_password_on_a_dev_machine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FLEET_AGENT_ALLOW_DEV_SECRETS", "true")
    monkeypatch.setenv("FLEET_AGENT_DB_READER_PASSWORD", PUBLISHED_DEV_READER_PASSWORD)
    settings = DbAdminSettings()
    assert settings.db_reader_password is not None


def test_the_env_example_still_uses_the_published_dev_password() -> None:
    # If .env.example changes its example value, the constant must follow, or the guard is moot.
    from pathlib import Path

    example = Path(__file__).resolve().parents[4] / ".env.example"
    expected_line = f"FLEET_AGENT_DB_READER_PASSWORD={PUBLISHED_DEV_READER_PASSWORD}"
    assert expected_line in example.read_text(encoding="utf-8").splitlines()


def test_the_token_cache_ttl_defaults_to_60_s_and_is_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert FleetAgentSettings().token_cache_ttl_s == 60
    monkeypatch.setenv("FLEET_AGENT_TOKEN_CACHE_TTL_S", "0")
    assert FleetAgentSettings().token_cache_ttl_s == 0
    monkeypatch.setenv("FLEET_AGENT_TOKEN_CACHE_TTL_S", "301")
    with pytest.raises(ValidationError):
        FleetAgentSettings()


def test_the_memory_is_on_by_default_in_a_local_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = FleetAgentSettings()
    assert settings.memory_enabled is True
    assert settings.memory_dir == ".fleet-agent-memory"
    monkeypatch.setenv("FLEET_AGENT_MEMORY_ENABLED", "false")
    monkeypatch.setenv("FLEET_AGENT_MEMORY_DIR", "var/memory")
    settings = FleetAgentSettings()
    assert (settings.memory_enabled, settings.memory_dir) == (False, "var/memory")


def test_the_mongo_tools_are_off_by_default() -> None:
    assert FleetAgentSettings().mongo_mcp_url is None


@pytest.mark.parametrize(
    "url",
    [
        "mongodb://robofleet:pw@127.0.0.1:27017/?authSource=admin",  # the administrator
        "mongodb://pw@127.0.0.1:27017/fleet_agent",  # no user name (a password only)
        "mongodb://127.0.0.1:27017/fleet_agent",  # no credentials at all
        "mongodb+srv://fleet_agent_mcp_reader:pw@cluster.example.net/fleet_agent",  # DNS lookup
        "mongodb://fleet_agent_mcp_reader:pw@localhost:27017/fleet_agent",
        "postgresql://fleet_agent_mcp_reader:pw@127.0.0.1/fleet_agent",
        "mongodb://fleet_agent_mcp_reader:pw@127.0.0.1:99999/fleet_agent",  # invalid port
    ],
)
def test_the_mongo_url_must_log_in_as_the_mcp_reader(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("FLEET_AGENT_MONGO_MCP_URL", url)
    with pytest.raises(ValidationError) as error:
        FleetAgentSettings()
    assert "pw@" not in str(error.value)


def test_the_mongo_url_is_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "mongodb://fleet_agent_mcp_reader:mongo-pw-1234@127.0.0.1:27017/fleet_agent"
    monkeypatch.setenv("FLEET_AGENT_MONGO_MCP_URL", url)
    settings = FleetAgentSettings()
    assert settings.mongo_mcp_url_value() == url
    assert "mongo-pw-1234" not in repr(settings)


@pytest.mark.parametrize(
    ("url", "accepted"),
    [
        ("mongodb://fleet_agent_mcp_reader:pw@127.0.0.1:27017/fleet_agent", True),
        ("mongodb://fleet_agent_mcp_reader:pw@[::1]:27017/fleet_agent", True),
        ("mongodb://fleet_agent_mcp_reader:pw@db.example.net:27017/fleet_agent", False),
        ("mongodb://fleet_agent_mcp_reader:pw@10.0.0.5:27017/fleet_agent?tls=false", False),
        ("mongodb://fleet_agent_mcp_reader:pw@db.example.net:27017/fleet_agent?tls=true", True),
    ],
)
def test_the_mongo_url_needs_a_loopback_host_or_tls(
    monkeypatch: pytest.MonkeyPatch, url: str, accepted: bool
) -> None:
    monkeypatch.setenv("FLEET_AGENT_MONGO_MCP_URL", url)
    if accepted:
        assert FleetAgentSettings().mongo_mcp_url_value() == url
        return
    with pytest.raises(ValidationError) as error:
        FleetAgentSettings()
    assert "must name 127.0.0.1 or ::1, or set tls=true" in str(error.value)
    assert "pw@" not in str(error.value)


# --- the maintenance copilot's INSERT-only role (ADR-0020) -----------------------------------

WRITER_URL = "postgresql://fleet_agent_work_order_writer:writer-sekrit@127.0.0.1/robofleet"


def test_the_work_order_url_is_off_by_default_and_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    assert FleetAgentSettings().work_order_database_url_value() is None
    monkeypatch.setenv("FLEET_AGENT_WORK_ORDER_DATABASE_URL", WRITER_URL)
    settings = FleetAgentSettings()
    assert settings.work_order_database_url_value() == WRITER_URL
    assert "writer-sekrit" not in repr(settings)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://fleet_agent_reader:writer-sekrit@127.0.0.1/robofleet",
        "postgresql://robofleet:writer-sekrit@127.0.0.1/robofleet",
        WRITER_URL + "?user=robofleet",  # the query would override the user info
    ],
)
def test_the_work_order_url_must_log_in_as_the_writer(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("FLEET_AGENT_WORK_ORDER_DATABASE_URL", url)
    with pytest.raises(ValidationError) as caught:
        FleetAgentSettings()
    lines = " ".join(describe_errors(caught.value))
    assert lines.startswith("FLEET_AGENT_WORK_ORDER_DATABASE_URL:")
    assert "sekrit" not in lines


def test_the_admin_url_may_not_be_the_writer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLEET_AGENT_DB_ADMIN_URL", WRITER_URL)
    with pytest.raises(ValidationError):
        DbAdminSettings()


def test_the_writer_password_is_optional_and_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    assert DbAdminSettings().db_writer_password is None
    monkeypatch.setenv("FLEET_AGENT_DB_WRITER_PASSWORD", PUBLISHED_DEV_WRITER_PASSWORD)
    with pytest.raises(ValidationError):
        DbAdminSettings()
    monkeypatch.setenv("FLEET_AGENT_ALLOW_DEV_SECRETS", "true")
    assert DbAdminSettings().db_writer_password is not None
    monkeypatch.setenv("FLEET_AGENT_DB_WRITER_PASSWORD", "short")
    with pytest.raises(ValidationError):
        DbAdminSettings()


def test_the_env_example_uses_the_published_dev_writer_password() -> None:
    from pathlib import Path

    example = Path(__file__).resolve().parents[4] / ".env.example"
    expected_line = f"FLEET_AGENT_DB_WRITER_PASSWORD={PUBLISHED_DEV_WRITER_PASSWORD}"
    assert expected_line in example.read_text(encoding="utf-8").splitlines()


# --- the in-cluster mode (ADR-0021 code change 1) --------------------------------------------

CLUSTER_BACKEND = "http://backend.robofleet.svc.cluster.local.:3000"
CLUSTER_MONGO = (
    "mongodb://fleet_agent_mcp_reader:pw@mongo.robofleet.svc.cluster.local.:27017/"
    "fleet_agent?authSource=fleet_agent"
)


@pytest.fixture
def in_a_pod(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.96.0.1")
    monkeypatch.setenv("FLEET_AGENT_IN_CLUSTER", "true")


@pytest.fixture(autouse=True)
def not_in_a_pod(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)


def test_the_in_cluster_mode_is_off_by_default_and_binds_the_loopback() -> None:
    settings = FleetAgentSettings()
    assert settings.in_cluster is False
    assert settings.bind_host == "127.0.0.1"


def test_being_in_a_pod_alone_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.96.0.1")
    monkeypatch.setenv("FLEET_AGENT_BACKEND_URL", CLUSTER_BACKEND)
    with pytest.raises(ValidationError):
        FleetAgentSettings()
    monkeypatch.delenv("FLEET_AGENT_BACKEND_URL")
    assert FleetAgentSettings().bind_host == "127.0.0.1"


@pytest.mark.usefixtures("in_a_pod")
def test_the_in_cluster_mode_binds_every_interface_and_accepts_service_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FLEET_AGENT_BACKEND_URL", CLUSTER_BACKEND)
    monkeypatch.setenv("FLEET_AGENT_MONGO_MCP_URL", CLUSTER_MONGO)
    settings = FleetAgentSettings()
    assert settings.in_cluster is True
    assert settings.bind_host == IN_CLUSTER_BIND_HOST == "0.0.0.0"  # noqa: S104
    assert settings.backend_url == CLUSTER_BACKEND
    assert settings.mongo_mcp_url_value() == CLUSTER_MONGO


@pytest.mark.usefixtures("in_a_pod")
def test_the_loopback_still_works_in_the_in_cluster_mode() -> None:
    assert FleetAgentSettings().backend_url == "http://127.0.0.1:3000"


def test_the_in_cluster_mode_is_refused_outside_a_pod(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLEET_AGENT_IN_CLUSTER", "true")
    with pytest.raises(ValidationError) as caught:
        FleetAgentSettings()
    lines = describe_errors(caught.value)
    assert any(
        "FLEET_AGENT_IN_CLUSTER" in line and "KUBERNETES_SERVICE_HOST" in line for line in lines
    )
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "  ")
    with pytest.raises(ValidationError):
        FleetAgentSettings()


@pytest.mark.parametrize("value", ["TRUE", " true ", "False", "false"])
def test_the_flag_takes_true_or_false_in_any_case(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.96.0.1")
    monkeypatch.setenv("FLEET_AGENT_IN_CLUSTER", value)
    assert FleetAgentSettings().in_cluster is (value.strip().lower() == "true")


@pytest.mark.parametrize("value", ["1", "yes", "on", "t", "y", "0", "no", "enabled"])
def test_the_flag_refuses_every_other_value(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.96.0.1")
    monkeypatch.setenv("FLEET_AGENT_IN_CLUSTER", value)
    with pytest.raises(ValidationError) as caught:
        FleetAgentSettings()
    assert any("must be true or false" in line for line in describe_errors(caught.value))


@pytest.mark.usefixtures("in_a_pod")
@pytest.mark.parametrize(
    "url",
    [
        "http://backend.robofleet.svc.cluster.local:3000",  # relative: no trailing dot
        "http://backend.robofleet.svc.cluster.local..:3000",  # two dots
        "http://backend:3000",  # short name
        "http://backend.robofleet:3000",
        "http://backend.robofleet.svc:3000",
        "http://backend.robofleet.svc.example.org.:3000",  # another cluster domain
        "http://a.b.backend.robofleet.svc.cluster.local.:3000",  # extra labels
        "http://backend.robofleet.svc.cluster.local.evil.com.:3000",  # look-alike suffix
        "http://10.96.12.34:3000",  # a ClusterIP (any address could be outside the cluster)
        "http://back%65nd.robofleet.svc.cluster.local.:3000",  # percent-encoded
        "http://bäckend.robofleet.svc.cluster.local.:3000",  # non-ASCII
        "http://-backend.robofleet.svc.cluster.local.:3000",  # invalid label
        "http://backend.robofleet.svc.cluster.local.:0",  # port 0
        "http://backend.robofleet.svc.cluster.local.:65536",  # port too high
        "http://backend.robofleet.svc.cluster.local.:abc",
        "http://user:pw@backend.robofleet.svc.cluster.local.:3000",  # credentials
        "http://backend.robofleet.svc.cluster.local.:3000/api",  # a path
    ],
)
def test_the_in_cluster_mode_refuses_every_other_plain_http_backend(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("FLEET_AGENT_BACKEND_URL", url)
    with pytest.raises(ValidationError) as caught:
        FleetAgentSettings()
    assert "pw@" not in str(caught.value)


@pytest.mark.usefixtures("in_a_pod")
def test_https_to_any_host_stays_allowed_in_the_in_cluster_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FLEET_AGENT_BACKEND_URL", "https://api.example.org")
    assert FleetAgentSettings().backend_url == "https://api.example.org"


@pytest.mark.usefixtures("in_a_pod")
@pytest.mark.parametrize(
    ("url", "accepted"),
    [
        (CLUSTER_MONGO, True),
        ("mongodb://fleet_agent_mcp_reader:pw@MONGO.robofleet.svc.cluster.local.:27017/x", True),
        ("mongodb://fleet_agent_mcp_reader:pw@127.0.0.1:27017/fleet_agent", True),
        ("mongodb://fleet_agent_mcp_reader:pw@mongo.robofleet.svc.cluster.local:27017/x", False),
        ("mongodb://fleet_agent_mcp_reader:pw@mongo:27017/fleet_agent", False),
        ("mongodb://fleet_agent_mcp_reader:pw@10.96.0.20:27017/fleet_agent", False),
        ("mongodb://fleet_agent_mcp_reader:pw@mongo.robofleet.svc.example.org.:27017/x", False),
        # Every host of a replica-set list must pass, not only the first.
        (
            "mongodb://fleet_agent_mcp_reader:pw@mongo.robofleet.svc.cluster.local.:27017,"
            "db.example.net:27017/x",
            False,
        ),
        ("mongodb://fleet_agent_mcp_reader:pw@mongo.robofleet.svc.cluster.local.:0/x", False),
        ("mongodb://robofleet:pw@mongo.robofleet.svc.cluster.local.:27017/x", False),  # root
    ],
)
def test_the_in_cluster_mongo_url(
    monkeypatch: pytest.MonkeyPatch, url: str, accepted: bool
) -> None:
    monkeypatch.setenv("FLEET_AGENT_MONGO_MCP_URL", url)
    if accepted:
        assert FleetAgentSettings().mongo_mcp_url_value() == url
        return
    with pytest.raises(ValidationError) as caught:
        FleetAgentSettings()
    assert "pw@" not in str(caught.value)


def test_the_service_name_is_refused_for_mongo_outside_the_in_cluster_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.96.0.1")
    monkeypatch.setenv("FLEET_AGENT_MONGO_MCP_URL", CLUSTER_MONGO)
    with pytest.raises(ValidationError) as caught:
        FleetAgentSettings()
    assert "must name 127.0.0.1 or ::1, or set tls=true" in str(caught.value)


@pytest.mark.usefixtures("in_a_pod")
@pytest.mark.parametrize(
    "url",
    [
        # U+212A KELVIN SIGN: "\u212a".lower() == "k", so lowercasing alone would accept it.
        "http://bac\u212aend.robofleet.svc.cluster.local.:3000",
        "http://backend.robofleet.svc.cluster.\u212c.:3000",
    ],
)
def test_a_non_ascii_name_that_lowercases_to_ascii_is_refused(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    from robofleet_fleet_agent.config.connection_urls import is_in_cluster_service_host

    assert not is_in_cluster_service_host("bac\u212aend.robofleet.svc.cluster.local.")
    monkeypatch.setenv("FLEET_AGENT_BACKEND_URL", url)
    with pytest.raises(ValidationError):
        FleetAgentSettings()


@pytest.mark.usefixtures("in_a_pod")
def test_a_non_ascii_mongo_host_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "mongodb://fleet_agent_mcp_reader:pw@mongo.robofleet.svc.cluster.local.:27017/x"
    monkeypatch.setenv("FLEET_AGENT_MONGO_MCP_URL", url.replace("mongo.", "mong\u212a.", 1))
    with pytest.raises(ValidationError):
        FleetAgentSettings()


@pytest.mark.parametrize(
    "option",
    [
        "tlsInsecure=true",
        "tlsAllowInvalidCertificates=true",
        "tlsAllowInvalidHostnames=true",
        "TLSINSECURE=true",
    ],
)
def test_options_that_turn_tls_checks_off_are_refused(
    monkeypatch: pytest.MonkeyPatch, option: str
) -> None:
    url = f"mongodb://fleet_agent_mcp_reader:pw@db.example.net:27017/fleet_agent?tls=true&{option}"
    monkeypatch.setenv("FLEET_AGENT_MONGO_MCP_URL", url)
    with pytest.raises(ValidationError) as caught:
        FleetAgentSettings()
    assert "pw@" not in str(caught.value)


@pytest.mark.usefixtures("in_a_pod")
def test_the_chart_mongo_url_with_direct_connection_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = CLUSTER_MONGO + "&directConnection=true"
    monkeypatch.setenv("FLEET_AGENT_MONGO_MCP_URL", url)
    assert FleetAgentSettings().mongo_mcp_url_value() == url

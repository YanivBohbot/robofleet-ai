"""Unit tests of `robofleet-telemetry-worker-db` (Phase 2 step H1) without MongoDB: its settings
(published dev passwords, admin URL rules, TTL bounds), the decision taken on an existing
`samples` collection, and the command's exit codes and output (never a secret).
The real MongoDB behaviour is in test_telemetry_mongo_setup_integration.py."""

from typing import Any

import pytest
from pydantic import ValidationError
from pymongo.errors import ServerSelectionTimeoutError

from robofleet_telemetry_worker import mongo_setup
from robofleet_telemetry_worker.mongo_setup import (
    DEFAULT_HISTORY_TTL_S,
    MongoSetupSettings,
    SamplesAction,
    SetupConflictError,
    plan_samples,
)

GOOD_ADMIN_URL = "mongodb://robofleet:test-only-root-password@127.0.0.1:27017/?authSource=admin"
GOOD_WRITER_PASSWORD = "test-only-writer-password"
SETUP_VARIABLES = (
    "TELEMETRY_MONGO_ADMIN_URL",
    "TELEMETRY_MONGO_WRITER_PASSWORD",
    "TELEMETRY_HISTORY_TTL_S",
    "TELEMETRY_ALLOW_DEV_SECRETS",
)


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in SETUP_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _settings(env: pytest.MonkeyPatch, **variables: str) -> MongoSetupSettings:
    for name, value in variables.items():
        env.setenv(name, value)
    return MongoSetupSettings()


# --- settings ----------------------------------------------------------------------------------


def test_settings_read_the_telemetry_variables(env: pytest.MonkeyPatch) -> None:
    settings = _settings(
        env,
        TELEMETRY_MONGO_ADMIN_URL=GOOD_ADMIN_URL,
        TELEMETRY_MONGO_WRITER_PASSWORD=GOOD_WRITER_PASSWORD,
        TELEMETRY_HISTORY_TTL_S="86400",
    )
    assert settings.mongo_admin_url is not None
    assert settings.mongo_admin_url.get_secret_value() == GOOD_ADMIN_URL
    assert settings.mongo_writer_password is not None
    assert settings.history_ttl_s == 86_400


def test_the_default_ttl_is_thirty_days(env: pytest.MonkeyPatch) -> None:
    assert DEFAULT_HISTORY_TTL_S == 30 * 24 * 3600
    assert _settings(env).history_ttl_s == DEFAULT_HISTORY_TTL_S


@pytest.mark.parametrize("ttl", ["0", "59", "31622401", "abc"])
def test_a_ttl_outside_its_bounds_is_refused(env: pytest.MonkeyPatch, ttl: str) -> None:
    with pytest.raises(ValidationError):
        _settings(env, TELEMETRY_HISTORY_TTL_S=ttl)


def test_the_published_writer_password_is_refused_without_the_dev_flag(
    env: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValidationError, match="published dev-only example"):
        _settings(env, TELEMETRY_MONGO_WRITER_PASSWORD=mongo_setup.PUBLISHED_DEV_WRITER_PASSWORD)


def test_the_published_writer_password_is_accepted_with_the_dev_flag(
    env: pytest.MonkeyPatch,
) -> None:
    settings = _settings(
        env,
        TELEMETRY_ALLOW_DEV_SECRETS="true",
        TELEMETRY_MONGO_WRITER_PASSWORD=mongo_setup.PUBLISHED_DEV_WRITER_PASSWORD,
    )
    assert settings.mongo_writer_password is not None


def test_a_short_writer_password_is_refused(env: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValidationError, match="at least 12 characters"):
        _settings(env, TELEMETRY_MONGO_WRITER_PASSWORD="short-pass")


def test_the_published_root_password_is_refused_without_the_dev_flag(
    env: pytest.MonkeyPatch,
) -> None:
    url = "mongodb://robofleet:mongo-dev-only@127.0.0.1:27017/?authSource=admin"
    with pytest.raises(ValidationError, match="published dev-only root password"):
        _settings(env, TELEMETRY_MONGO_ADMIN_URL=url)
    assert _settings(env, TELEMETRY_ALLOW_DEV_SECRETS="true").mongo_admin_url is not None


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("mongodb+srv://robofleet:test-only-x@cluster.example/", "mongodb://"),
        ("mongodb://robofleet:test-only-x@localhost:27017/", "127.0.0.1"),
        ("mongodb://127.0.0.1:27017/", "administrator"),
        ("mongodb://telemetry_writer:test-only-x@127.0.0.1:27017/", "administrator"),
        ("mongodb://robofleet:päss@127.0.0.1:27017/", "ASCII"),
        ("mongodb://robofleet:test-only-x@127.0.0.1:notaport/", "valid MongoDB"),
    ],
)
def test_an_unusable_admin_url_is_refused(env: pytest.MonkeyPatch, url: str, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _settings(env, TELEMETRY_MONGO_ADMIN_URL=url)


def test_a_refused_admin_url_is_never_echoed(env: pytest.MonkeyPatch) -> None:
    url = "mongodb://robofleet:test-only-SECRET-VALUE@localhost:27017/"
    with pytest.raises(ValidationError) as caught:
        _settings(env, TELEMETRY_MONGO_ADMIN_URL=url)
    lines = mongo_setup.describe_errors(caught.value)
    assert lines
    assert all("SECRET-VALUE" not in line for line in lines)
    assert lines[0].startswith("TELEMETRY_MONGO_ADMIN_URL:")


def test_the_validation_error_text_hides_the_input(env: pytest.MonkeyPatch) -> None:
    # Someone printing or logging the exception itself must not leak the value either.
    with pytest.raises(ValidationError) as caught:
        _settings(env, TELEMETRY_MONGO_WRITER_PASSWORD="tiny-SECRET")
    assert "tiny-SECRET" not in str(caught.value)
    assert "tiny-SECRET" not in repr(caught.value)


# --- what to do with an existing collection ------------------------------------------------------


def _info(**options: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "name": "samples",
        "type": "timeseries",
        "options": {
            "timeseries": {
                "timeField": "ingested_at",
                "metaField": "meta",
                "granularity": "seconds",
                "bucketMaxSpanSeconds": 3600,  # MongoDB adds it; it must be ignored
            },
            "expireAfterSeconds": DEFAULT_HISTORY_TTL_S,
        },
    }
    base["options"].update(options)
    return base


def test_a_missing_collection_is_created() -> None:
    assert plan_samples(None, DEFAULT_HISTORY_TTL_S) is SamplesAction.CREATE


def test_a_matching_collection_is_left_unchanged() -> None:
    assert plan_samples(_info(), DEFAULT_HISTORY_TTL_S) is SamplesAction.UNCHANGED


def test_a_different_ttl_is_updated() -> None:
    assert plan_samples(_info(), 86_400) is SamplesAction.UPDATE_TTL
    assert plan_samples(_info(expireAfterSeconds=None), 86_400) is SamplesAction.UPDATE_TTL


def test_a_plain_collection_cannot_become_time_series() -> None:
    info = {"name": "samples", "type": "collection", "options": {}}
    with pytest.raises(SetupConflictError, match="not a time-series collection"):
        plan_samples(info, DEFAULT_HISTORY_TTL_S)


@pytest.mark.parametrize(
    ("field", "value"),
    [("timeField", "occurred_at"), ("metaField", "metadata"), ("granularity", "minutes")],
)
def test_a_different_time_series_shape_is_a_conflict(field: str, value: str) -> None:
    info = _info()
    info["options"]["timeseries"][field] = value
    with pytest.raises(SetupConflictError, match=field):
        plan_samples(info, DEFAULT_HISTORY_TTL_S)


# --- the command ---------------------------------------------------------------------------------


def test_missing_variables_exit_2_and_name_them(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert mongo_setup.main([]) == 2
    err = capsys.readouterr().err
    assert "TELEMETRY_MONGO_ADMIN_URL is not set" in err
    assert "TELEMETRY_MONGO_WRITER_PASSWORD is not set" in err


def test_an_invalid_variable_exits_2_without_its_value(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env.setenv("TELEMETRY_MONGO_ADMIN_URL", GOOD_ADMIN_URL)
    env.setenv("TELEMETRY_MONGO_WRITER_PASSWORD", "tiny-SECRET")
    assert mongo_setup.main([]) == 2
    err = capsys.readouterr().err
    assert "TELEMETRY_MONGO_WRITER_PASSWORD" in err
    assert "tiny-SECRET" not in err


def test_a_mongodb_error_exits_1_with_its_class_only(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env.setenv("TELEMETRY_MONGO_ADMIN_URL", GOOD_ADMIN_URL)
    env.setenv("TELEMETRY_MONGO_WRITER_PASSWORD", GOOD_WRITER_PASSWORD)

    def refuse(*_args: object, **_kwargs: object) -> list[str]:
        raise ServerSelectionTimeoutError(f"cannot reach {GOOD_ADMIN_URL}")

    env.setattr(mongo_setup, "apply_all", refuse)
    assert mongo_setup.main([]) == 1
    captured = capsys.readouterr()
    assert "ServerSelectionTimeoutError" in captured.err
    assert "test-only-root-password" not in captured.err + captured.out


def test_a_conflict_exits_1_with_its_reason(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env.setenv("TELEMETRY_MONGO_ADMIN_URL", GOOD_ADMIN_URL)
    env.setenv("TELEMETRY_MONGO_WRITER_PASSWORD", GOOD_WRITER_PASSWORD)

    def conflict(*_args: object, **_kwargs: object) -> list[str]:
        raise SetupConflictError("telemetry.samples is not a time-series collection")

    env.setattr(mongo_setup, "apply_all", conflict)
    assert mongo_setup.main([]) == 1
    assert "not a time-series collection" in capsys.readouterr().err


def test_success_prints_the_steps_and_no_secret(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env.setenv("TELEMETRY_MONGO_ADMIN_URL", GOOD_ADMIN_URL)
    env.setenv("TELEMETRY_MONGO_WRITER_PASSWORD", GOOD_WRITER_PASSWORD)
    env.setenv("TELEMETRY_HISTORY_TTL_S", "3600")
    calls: list[tuple[str, str, int]] = []

    def record(admin_url: str, writer_password: str, ttl_s: int) -> list[str]:
        calls.append((admin_url, writer_password, ttl_s))
        return ["collection samples (created)", "user telemetry_writer"]

    env.setattr(mongo_setup, "apply_all", record)
    assert mongo_setup.main([]) == 0
    assert calls == [(GOOD_ADMIN_URL, GOOD_WRITER_PASSWORD, 3600)]
    captured = capsys.readouterr()
    assert "applied collection samples (created)" in captured.out
    assert GOOD_WRITER_PASSWORD not in captured.out + captured.err
    assert "test-only-root-password" not in captured.out + captured.err

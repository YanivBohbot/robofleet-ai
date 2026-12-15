"""Kafka mode wiring: env config, then registration, then the run on a KafkaSink (fakes only)."""

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from simulator_fakes import FakeBackend, FakeProducer

from robofleet_simulator.config import ConfigError, KafkaModeConfig
from robofleet_simulator.engine import run_correlation_id
from robofleet_simulator.kafka_mode import KafkaRunReport, run_kafka_mode
from robofleet_simulator.kafka_sink import KafkaSinkError
from robofleet_simulator.registration import ApiCredentials, RegistrationError, RetryPolicy
from robofleet_simulator.scenario import Scenario, load_scenario

SCENARIO = Path(__file__).resolve().parents[1] / "scenarios" / "warehouse-1.yaml"
PASSWORD = "test-only-simulator-pw"
CONFIG = KafkaModeConfig(
    api_base_url="http://backend.test",
    credentials=ApiCredentials(email="simulator@robofleet.local", password=PASSWORD),
    bootstrap_servers="127.0.0.1:9092",
)


# --- config ----------------------------------------------------------------------------------


def test_config_defaults_need_only_the_password() -> None:
    config = KafkaModeConfig.from_env({"SIM_API_PASSWORD": PASSWORD})
    assert config.api_base_url == "http://127.0.0.1:3000"
    assert config.credentials == ApiCredentials("simulator@robofleet.local", PASSWORD)
    assert config.bootstrap_servers == "127.0.0.1:9092"


def test_config_reads_every_variable() -> None:
    config = KafkaModeConfig.from_env(
        {
            "SIM_API_PASSWORD": PASSWORD,
            "SIM_API_EMAIL": "other@robofleet.local",
            "SIM_API_BASE_URL": "https://api.example.test/",
            "KAFKA_BOOTSTRAP_SERVERS": "127.0.0.1:19092",
        }
    )
    assert config.credentials.email == "other@robofleet.local"
    assert config.api_base_url == "https://api.example.test"
    assert config.bootstrap_servers == "127.0.0.1:19092"


@pytest.mark.parametrize("env", [{}, {"SIM_API_PASSWORD": ""}, {"SIM_API_PASSWORD": "  "}])
def test_config_requires_the_password(env: dict[str, str]) -> None:
    with pytest.raises(ConfigError, match="SIM_API_PASSWORD"):
        KafkaModeConfig.from_env(env)


def _base_url(value: str) -> str:
    return KafkaModeConfig.from_env(
        {"SIM_API_PASSWORD": PASSWORD, "SIM_API_BASE_URL": value}
    ).api_base_url


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("http://127.0.0.1:3000", "http://127.0.0.1:3000"),
        ("http://[::1]:3000/", "http://[::1]:3000"),
        ("http://LOCALHOST:3000", "http://localhost:3000"),
        ("https://api.example.test", "https://api.example.test"),
        ("https://api.example.test:8443/", "https://api.example.test:8443"),
    ],
)
def test_config_accepts_loopback_http_and_any_https(value: str, expected: str) -> None:
    assert _base_url(value) == expected


@pytest.mark.parametrize(
    "value",
    ["ftp://x", "not a url", "http://", "http://127.0.0.1:3000/api?x=1", "http://127.0.0.1#f"],
)
def test_config_rejects_a_base_url_that_is_not_a_plain_http_origin(value: str) -> None:
    with pytest.raises(ConfigError, match="SIM_API_BASE_URL"):
        _base_url(value)


@pytest.mark.parametrize("value", ["http://api.example.test", "http://10.0.0.5:3000"])
def test_config_requires_https_off_loopback(value: str) -> None:
    # The service-account password would cross the network in clear text.
    with pytest.raises(ConfigError, match="https"):
        _base_url(value)


@pytest.mark.parametrize(
    "value",
    [
        "http://127.0.0.1:3000@other-host",  # looks local, is not: the host is other-host
        "https://someone:url-secret@api.example.test",
    ],
)
def test_config_rejects_userinfo_without_echoing_it(value: str) -> None:
    with pytest.raises(ConfigError, match="SIM_API_BASE_URL") as caught:
        _base_url(value)
    assert "url-secret" not in str(caught.value)
    assert "127.0.0.1:3000@" not in str(caught.value)


def test_config_repr_hides_the_password() -> None:
    assert PASSWORD not in repr(KafkaModeConfig.from_env({"SIM_API_PASSWORD": PASSWORD}))


# --- run ---------------------------------------------------------------------------------------


def _run(
    backend: FakeBackend, producer: FakeProducer, scenario: Scenario | None = None
) -> tuple[KafkaRunReport, list[int]]:
    """Returns the report and, for each producer creation, how many robot POSTs had happened."""
    posts_at_creation: list[int] = []

    def producer_factory(bootstrap_servers: str, client_id: str) -> FakeProducer:
        assert bootstrap_servers == CONFIG.bootstrap_servers
        posts_at_creation.append(len(backend.calls("/api/v1/robots")))
        return producer

    async def no_sleep(_: float) -> None:
        return None

    report = asyncio.run(
        run_kafka_mode(
            scenario if scenario is not None else load_scenario(SCENARIO),
            CONFIG,
            duration_s=2.0,
            real_time_factor=0,
            instance_id="sim-1",
            transport=backend.transport(),
            producer_factory=producer_factory,
            retry=RetryPolicy(max_attempts=2, base_delay_s=0.0),
            sleep=no_sleep,
        )
    )
    return report, posts_at_creation


def test_robots_are_registered_before_any_event_is_published() -> None:
    backend, producer = FakeBackend(), FakeProducer()
    report, posts_at_creation = _run(backend, producer)

    assert posts_at_creation == [5]  # the producer only exists once all 5 robots are registered
    assert len(report.registered) == 5
    assert report.stats.emitted == 30
    assert report.delivered == 30
    assert len(producer.produced) == 30
    assert {r["key"] for r in producer.produced} == {r.robot_id for r in report.registered}


def test_registration_and_events_share_the_run_correlation_id() -> None:
    backend, producer = FakeBackend(), FakeProducer()
    _run(backend, producer)
    expected = run_correlation_id(load_scenario(SCENARIO))

    assert {r.headers["x-correlation-id"] for r in backend.requests} == {expected}
    assert {json.loads(r["value"])["correlation_id"] for r in producer.produced} == {expected}


def test_a_registration_failure_publishes_nothing() -> None:
    backend = FakeBackend(robot_replies=[httpx.Response(409)])
    producer = FakeProducer()
    with pytest.raises(RegistrationError):
        _run(backend, producer)
    assert producer.produced == []


def test_a_missing_topic_stops_the_run_before_it_starts() -> None:
    producer = FakeProducer(topics={})
    with pytest.raises(KafkaSinkError, match="not available"):
        _run(FakeBackend(), producer)
    assert producer.produced == []


def test_the_http_client_ignores_proxy_and_netrc_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    # trust_env=False: an HTTP(S)_PROXY or .netrc in the environment must not redirect the
    # service-account credentials away from SIM_API_BASE_URL.
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    built: list[dict[str, Any]] = []
    original = httpx.AsyncClient

    class SpyClient(original):  # type: ignore[misc, valid-type]
        def __init__(self, **kwargs: Any) -> None:
            built.append(kwargs)
            super().__init__(**kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", SpyClient)
    _run(FakeBackend(), FakeProducer())

    [kwargs] = built
    assert kwargs["trust_env"] is False
    assert kwargs["base_url"] == CONFIG.api_base_url


# --- producer boot epoch (ADR-0018) ------------------------------------------------------------


def _run_with_epoch(producer: FakeProducer, **epoch_args: Any) -> None:
    async def no_sleep(_: float) -> None:
        return None

    asyncio.run(
        run_kafka_mode(
            load_scenario(SCENARIO),
            CONFIG,
            duration_s=2.0,
            real_time_factor=0,
            instance_id="sim-1",
            transport=FakeBackend().transport(),
            producer_factory=lambda _servers, _client: producer,
            retry=RetryPolicy(max_attempts=2, base_delay_s=0.0),
            sleep=no_sleep,
            **epoch_args,
        )
    )


def test_kafka_mode_stamps_every_event_with_the_boot_time_in_ms() -> None:
    producer = FakeProducer()
    reads: list[int] = []

    def wall_clock_ms() -> int:
        reads.append(1)
        return 1_796_981_400_123

    _run_with_epoch(producer, wall_clock_ms=wall_clock_ms)
    assert len(reads) == 1  # read once, at boot: one epoch for the whole run
    epochs = {json.loads(r["value"])["payload"]["boot_epoch"] for r in producer.produced}
    assert epochs == {1_796_981_400_123}


def test_kafka_mode_uses_an_explicit_boot_epoch_instead_of_the_clock() -> None:
    producer = FakeProducer()

    def must_not_read() -> int:
        raise AssertionError("the wall clock must not be read")

    _run_with_epoch(producer, boot_epoch=42, wall_clock_ms=must_not_read)
    assert {json.loads(r["value"])["payload"]["boot_epoch"] for r in producer.produced} == {42}

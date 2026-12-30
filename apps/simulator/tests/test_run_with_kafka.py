"""Kafka mode wiring: env config, then registration, then the run on a KafkaSink (fakes only)."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from simulator_fakes import TOKEN, FakeBackend, FakeProducer
from websockets.asyncio.client import ClientConnection
from websockets.asyncio.server import ServerConnection, serve

from robofleet_simulator.command_channel import open_connection
from robofleet_simulator.config import ConfigError, KafkaModeConfig
from robofleet_simulator.engine import run_correlation_id
from robofleet_simulator.kafka_sink import KafkaSinkError
from robofleet_simulator.registration import ApiCredentials, RegistrationError, RetryPolicy
from robofleet_simulator.run_with_kafka import KafkaRunReport, run_kafka_mode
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


# --- in-cluster mode (SIM_IN_CLUSTER, ADR-0021) ----------------------------------------------

SERVICE_URL = "http://backend.robofleet.svc.cluster.local.:3000"  # absolute name: one trailing dot
IN_POD = {"KUBERNETES_SERVICE_HOST": "10.96.0.1"}  # set by the kubelet in every container


def _in_cluster_base_url(value: str, flag: str = "true") -> str:
    return KafkaModeConfig.from_env(
        {"SIM_API_PASSWORD": PASSWORD, "SIM_API_BASE_URL": value, "SIM_IN_CLUSTER": flag, **IN_POD}
    ).api_base_url


@pytest.mark.parametrize("flag", ["true", "TRUE", " True "])
def test_in_cluster_mode_accepts_plain_http_to_an_absolute_service_name(flag: str) -> None:
    assert _in_cluster_base_url(SERVICE_URL + "/", flag) == SERVICE_URL


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("http://BACKEND.Robofleet.SVC.Cluster.Local.:3000", SERVICE_URL),  # httpx lowercases
        ("http://b.n.svc.cluster.local.", "http://b.n.svc.cluster.local."),  # 1-character labels
        (
            "http://my-backend-2.team-a.svc.cluster.local.:8080",
            "http://my-backend-2.team-a.svc.cluster.local.:8080",
        ),
        ("http://127.0.0.1:3000", "http://127.0.0.1:3000"),  # loopback still allowed
        ("https://api.example.test", "https://api.example.test"),  # https always allowed
    ],
)
def test_in_cluster_mode_accepted_hosts(value: str, expected: str) -> None:
    assert _in_cluster_base_url(value) == expected


@pytest.mark.parametrize("flag", [None, "", "false", "FALSE"])
def test_service_name_over_plain_http_is_refused_when_the_mode_is_off(flag: str | None) -> None:
    env = {"SIM_API_PASSWORD": PASSWORD, "SIM_API_BASE_URL": SERVICE_URL, **IN_POD}
    if flag is not None:
        env["SIM_IN_CLUSTER"] = flag
    with pytest.raises(ConfigError, match="https"):
        KafkaModeConfig.from_env(env)


@pytest.mark.parametrize(
    "pod_env", [{}, {"KUBERNETES_SERVICE_HOST": ""}, {"KUBERNETES_SERVICE_HOST": " "}]
)
def test_in_cluster_mode_is_refused_outside_a_pod(pod_env: dict[str, str]) -> None:
    # Outside a pod a `.local` name may be answered by mDNS or LLMNR on the LAN.
    env = {"SIM_API_PASSWORD": PASSWORD, "SIM_API_BASE_URL": SERVICE_URL, "SIM_IN_CLUSTER": "true"}
    with pytest.raises(ConfigError, match="KUBERNETES_SERVICE_HOST"):
        KafkaModeConfig.from_env({**env, **pod_env})


@pytest.mark.parametrize(
    "value",
    [
        # relative names: looked up with the search-list suffixes first (ndots:5)
        "http://backend.robofleet.svc.cluster.local:3000",  # no trailing dot
        "http://backend:3000",
        "http://backend.robofleet:3000",
        "http://backend.robofleet.svc:3000",
        "http://backend.robofleet.svc.cluster.local..:3000",  # two trailing dots
        "http://robofleet.svc.cluster.local.:3000",  # one label only before .svc
        "http://a.backend.robofleet.svc.cluster.local.:3000",  # three labels (pod hostnames etc.)
        "http://backend.robofleet.svc.cluster.local.evil.test:3000",  # suffix is not the end
        "http://backend.robofleet.svc.cluster.local.evil.test.:3000",
        "http://backend.robofleet.svc.cluster.localhost.:3000",
        "http://backend.robofleet.svc.example.local.:3000",  # another cluster domain
        "http://backend.robofleet.pod.cluster.local.:3000",  # not a Service name
        "http://-backend.robofleet.svc.cluster.local.:3000",  # label starts with a hyphen
        "http://backend-.robofleet.svc.cluster.local.:3000",  # label ends with a hyphen
        "http://back_end.robofleet.svc.cluster.local.:3000",  # underscore is not RFC 1123
        f"http://{'a' * 64}.robofleet.svc.cluster.local.:3000",  # label over 63 characters
        "http://backend%2Erobofleet.svc.cluster.local.:3000",  # percent-encoded dot
        "http://bäckend.robofleet.svc.cluster.local.:3000",  # unicode (IDNA) label
        "http://xn--bckend-cua.robofleet.svc.cluster.local:3000",  # punycode, relative
        "http://10.96.0.10:3000",  # a ClusterIP: an address, not a name
        "http://[fd00::10]:3000",
        "http://api.example.test",
    ],
)
def test_in_cluster_mode_refuses_every_other_plain_http_host(value: str) -> None:
    with pytest.raises(ConfigError, match="SIM_API_BASE_URL") as caught:
        _in_cluster_base_url(value)
    assert "svc.cluster.local." in str(caught.value)  # the message says what is accepted


def test_in_cluster_mode_refuses_a_backslash_userinfo_trick() -> None:
    # httpx reads `...local\@evil` as userinfo `...local\` and host `evil`.
    with pytest.raises(ConfigError, match="credentials"):
        _in_cluster_base_url("http://backend.robofleet.svc.cluster.local.\\@evil")


@pytest.mark.parametrize("port", ["0", "65536", "99999"])
def test_a_port_out_of_range_is_refused(port: str) -> None:
    with pytest.raises(ConfigError, match="port"):
        _in_cluster_base_url(f"http://backend.robofleet.svc.cluster.local.:{port}")
    with pytest.raises(ConfigError, match="port"):
        _base_url(f"http://127.0.0.1:{port}")


def test_in_cluster_mode_keeps_the_origin_and_userinfo_rules() -> None:
    with pytest.raises(ConfigError, match="credentials"):
        _in_cluster_base_url("http://u:url-secret@backend.robofleet.svc.cluster.local.:3000")
    with pytest.raises(ConfigError, match="origin only"):
        _in_cluster_base_url(SERVICE_URL + "/api")


@pytest.mark.parametrize("flag", ["1", "yes", "on", "enabled", "tru"])
def test_in_cluster_flag_must_be_true_or_false(flag: str) -> None:
    with pytest.raises(ConfigError, match="SIM_IN_CLUSTER"):
        _in_cluster_base_url("http://127.0.0.1:3000", flag)


def test_config_repr_hides_the_password() -> None:
    assert PASSWORD not in repr(KafkaModeConfig.from_env({"SIM_API_PASSWORD": PASSWORD}))


# --- run ---------------------------------------------------------------------------------------

OpenConnection = Callable[[str, str], AbstractAsyncContextManager[ClientConnection]]


class _NoConnection(AbstractAsyncContextManager[ClientConnection]):
    """A command channel that fails to open, or that waits for ever without an error to raise."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    async def __aenter__(self) -> ClientConnection:
        await asyncio.sleep(0)
        if self.error is None:
            await asyncio.Event().wait()
        raise self.error or AssertionError("unreachable")

    async def __aexit__(self, *_: object) -> None:
        return None


def _never_opens(url: str, token: str) -> _NoConnection:
    return _NoConnection()


def _run(
    backend: FakeBackend,
    producer: FakeProducer,
    scenario: Scenario | None = None,
    open_channel: OpenConnection = _never_opens,
    duration_s: float = 2.0,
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
            duration_s=duration_s,
            real_time_factor=0,
            instance_id="sim-1",
            transport=backend.transport(),
            producer_factory=producer_factory,
            open_channel=open_channel,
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

    assert len(built) == 2  # the registration, then the login of the command channel
    for kwargs in built:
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
            open_channel=_never_opens,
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


# --- command channel (ADR-0026) ----------------------------------------------------------------


def test_a_command_from_the_backend_reaches_the_robot() -> None:
    """End to end in Kafka mode: login, channel, command, and the stop in the telemetry."""
    producer, backend = FakeProducer(), FakeBackend()
    received: list[dict[str, Any]] = []
    close_codes: list[int | None] = []

    async def command_robot_1(connection: ServerConnection) -> None:
        received.append(json.loads(await connection.recv()))
        command = {
            "command_id": "019b0000-0000-7000-8000-000000000001",
            "robot_id": "rbt-sim-amr-0001",
            "type": "EMERGENCY_STOP",
            "expires_at": "2026-12-27T10:00:02Z",
            "mission_id": None,
            "target": None,
        }
        await connection.send(json.dumps({"event": "command", "data": command}))
        received.append(json.loads(await connection.recv()))
        await connection.wait_closed()
        close_codes.append(connection.close_code)

    @asynccontextmanager
    async def to_the_test_server(url: str, token: str) -> AsyncIterator[ClientConnection]:
        assert url == "ws://backend.test/api/v1/robot-channel"
        assert token == TOKEN
        async with serve(command_robot_1, "127.0.0.1", 0) as server:
            port = next(iter(server.sockets)).getsockname()[1]
            async with open_connection(f"ws://127.0.0.1:{port}", token) as connection:
                yield connection

    # Long enough for the messages to cross while the simulation runs as fast as possible.
    _run(backend, producer, open_channel=to_the_test_server, duration_s=300.0)

    assert [m["event"] for m in received] == ["hello", "command_result"]
    assert received[1]["data"]["result"] == "ACCEPTED"
    assert close_codes == [1000]
    last = [json.loads(r["value"]) for r in producer.produced if r["key"] == "rbt-sim-amr-0001"][-1]
    assert last["payload"]["operational_status"] == "EMERGENCY_STOPPED"
    # One login for the registration and one for the channel.
    assert len(backend.calls("/api/v1/auth/login")) == 2


def test_a_driver_of_kafka_mode_sees_the_robot_until_its_session_ends() -> None:
    """The simulation runs as fast as possible, so the silent session ends by itself."""
    received: list[dict[str, Any]] = []

    async def drive_robot_1(connection: ServerConnection) -> None:
        await connection.recv()  # hello
        command = {
            "command_id": "019b0000-0000-7000-8000-000000000001",
            "robot_id": "rbt-sim-amr-0001",
            "type": "START_MANUAL",
            "expires_at": "2099-01-01T00:00:00Z",  # this run reads the real clock
            "mission_id": None,
            "target": None,
            "session_id": "019b0000-0000-7000-8000-0000000000a1",
        }
        await connection.send(json.dumps({"event": "command", "data": command}))
        async for message in connection:
            received.append(json.loads(message))

    @asynccontextmanager
    async def to_the_test_server(url: str, token: str) -> AsyncIterator[ClientConnection]:
        async with serve(drive_robot_1, "127.0.0.1", 0) as server:
            port = next(iter(server.sockets)).getsockname()[1]
            async with open_connection(f"ws://127.0.0.1:{port}", token) as connection:
                yield connection

    _run(FakeBackend(), FakeProducer(), open_channel=to_the_test_server, duration_s=300.0)

    assert received[0]["event"] == "command_result"
    assert received[0]["data"]["result"] == "ACCEPTED"
    # The other messages are the hellos of robot 3 after its simulated network drop.
    states = [m["data"] for m in received if m["event"] == "driving_state"]
    # 5 s at 10 Hz. One more or less: the session may start between two reports.
    assert len(states) in (50, 51)
    assert [s["state"] for s in states].count("ENDED") == 1
    assert states[-1]["end_reason"] == "no_orders"


def test_a_broken_channel_does_not_stop_the_run() -> None:
    def refused(url: str, token: str) -> _NoConnection:
        return _NoConnection(ConnectionRefusedError())

    report, _ = _run(FakeBackend(), FakeProducer(), open_channel=refused)
    assert report.stats.emitted == 30
    assert report.delivered == 30

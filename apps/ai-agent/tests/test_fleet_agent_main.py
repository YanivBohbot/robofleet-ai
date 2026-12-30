"""The entry point refuses to start on tracing export or bad config, and never starts a server
in those cases. No OpenTelemetry SDK provider is ever installed."""

import os
from typing import Any

import pytest
import uvicorn
from opentelemetry import trace

from robofleet_fleet_agent import main as main_module


@pytest.fixture(autouse=True)
def started_servers(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    started: list[dict[str, Any]] = []
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: started.append(kwargs))
    for name in (
        "LANGSMITH_TRACING",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "FLEET_AGENT_PORT",
        "FLEET_AGENT_IN_CLUSTER",
        "KUBERNETES_SERVICE_HOST",
    ):
        monkeypatch.delenv(name, raising=False)
    return started


@pytest.mark.parametrize(
    ("name", "value"),
    [("LANGSMITH_TRACING", "true"), ("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318")],
)
def test_tracing_variables_stop_the_start(
    monkeypatch: pytest.MonkeyPatch, started_servers: list[dict[str, Any]], name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    assert main_module.main() == main_module.EXIT_CONFIG
    assert started_servers == []


def test_a_bad_setting_stops_the_start_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    started_servers: list[dict[str, Any]],
) -> None:
    monkeypatch.setenv("FLEET_AGENT_PORT", "not-a-port-xyz")
    assert main_module.main() == main_module.EXIT_CONFIG
    err = capsys.readouterr().err
    assert "FLEET_AGENT_PORT" in err
    assert "not-a-port-xyz" not in err
    assert started_servers == []


def test_a_good_start_binds_loopback_and_disables_the_otel_sdk(
    monkeypatch: pytest.MonkeyPatch, started_servers: list[dict[str, Any]]
) -> None:
    monkeypatch.delenv("OTEL_SDK_DISABLED", raising=False)
    assert main_module.main() == 0
    assert len(started_servers) == 1
    assert started_servers[0]["host"] == "127.0.0.1"
    assert started_servers[0]["access_log"] is False
    assert os.environ["OTEL_SDK_DISABLED"] == "true"
    # Strands exports only through an SDK provider that StrandsTelemetry would install.
    assert type(trace.get_tracer_provider()).__name__ == "ProxyTracerProvider"


def test_the_in_cluster_mode_binds_every_interface_of_the_pod(
    monkeypatch: pytest.MonkeyPatch, started_servers: list[dict[str, Any]]
) -> None:
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.96.0.1")
    monkeypatch.setenv("FLEET_AGENT_IN_CLUSTER", "true")
    assert main_module.main() == 0
    assert started_servers[0]["host"] == "0.0.0.0"  # noqa: S104 - the in-cluster bind


def test_the_in_cluster_mode_outside_a_pod_stops_the_start(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    started_servers: list[dict[str, Any]],
) -> None:
    monkeypatch.setenv("FLEET_AGENT_IN_CLUSTER", "true")
    assert main_module.main() == main_module.EXIT_CONFIG
    assert "FLEET_AGENT_IN_CLUSTER" in capsys.readouterr().err
    assert started_servers == []

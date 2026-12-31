"""The backend adapter's error mapping: 401 vs 403, and no raw exception escapes (no network)."""

import asyncio
from collections.abc import Callable

import httpx
import pytest

from robofleet_fleet_agent.agent.tools.backend.backend_client import (
    MAX_RESPONSE_BYTES,
    BackendClient,
    create_http_client,
)
from robofleet_fleet_agent.agent.tools.data_sources import (
    BackendAuthError,
    BackendError,
    BackendForbiddenError,
    BackendTransientError,
    BackendUnavailableError,
)


def _call(handler: httpx.MockTransport) -> None:
    async def scenario() -> None:
        async with create_http_client("http://127.0.0.1:3000", handler) as http:
            await BackendClient(http).caller_role(token="t", correlation_id="c")

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, BackendAuthError), (403, BackendForbiddenError), (500, BackendUnavailableError)],
)
def test_statuses_map_to_distinct_errors(status: int, expected: type[BackendError]) -> None:
    with pytest.raises(expected):
        _call(httpx.MockTransport(lambda request: httpx.Response(status)))


# --- transient (worth one more try) or not ------------------------------------------------------


def _raised_by(handler: Callable[[httpx.Request], httpx.Response]) -> BackendUnavailableError:
    with pytest.raises(BackendUnavailableError) as raised:
        _call(httpx.MockTransport(handler))
    return raised.value


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError("x"),
        httpx.ReadError("x"),
        httpx.ConnectTimeout("x"),
        httpx.ReadTimeout("x"),
        httpx.PoolTimeout("x"),
        httpx.RemoteProtocolError("Server disconnected without sending a response."),
    ],
    ids=lambda error: type(error).__name__,
)
def test_network_errors_and_timeouts_are_transient(error: Exception) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    raised = _raised_by(handler)
    assert type(raised) is BackendTransientError
    assert type(error).__name__ in str(raised)


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_a_5xx_is_transient(status: int) -> None:
    raised = _raised_by(lambda request: httpx.Response(status))
    assert type(raised) is BackendTransientError


@pytest.mark.parametrize("status", [204, 302, 404, 418, 429])
def test_any_other_unexpected_status_is_not_transient(status: int) -> None:
    raised = _raised_by(lambda request: httpx.Response(status))
    assert type(raised) is BackendUnavailableError


@pytest.mark.parametrize(
    "body",
    [b"not json", b"[1, 2]", b'"' + b"x" * (MAX_RESPONSE_BYTES + 1) + b'"'],
    ids=["invalid", "not_an_object", "too_large"],
)
def test_an_unusable_body_is_not_transient(body: bytes) -> None:
    raised = _raised_by(lambda request: httpx.Response(200, content=body))
    assert type(raised) is BackendUnavailableError


@pytest.mark.parametrize(
    "error",
    [RuntimeError("x"), httpx.InvalidURL("x"), httpx.UnsupportedProtocol("x")],
    ids=lambda error: type(error).__name__,
)
def test_an_unexpected_exception_is_not_transient(error: Exception) -> None:
    # A bug or a bad setting: the same call would fail the same way.
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    assert type(_raised_by(handler)) is BackendUnavailableError


def test_a_403_is_not_reported_as_a_bad_token() -> None:
    assert not issubclass(BackendForbiddenError, BackendAuthError)


def test_an_unexpected_transport_error_becomes_unavailable_without_its_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("internal detail 10.0.0.7")

    with pytest.raises(BackendUnavailableError) as raised:
        _call(httpx.MockTransport(handler))
    assert "10.0.0.7" not in str(raised.value)
    assert "RuntimeError" in str(raised.value)


def test_deeply_nested_json_becomes_unavailable_not_a_recursion_error() -> None:
    # 200,000 "[" is well under the 2 MiB cap, and too deep for the json parser (RecursionError).
    body = b"[" * 200_000
    with pytest.raises(BackendUnavailableError) as raised:
        _call(httpx.MockTransport(lambda request: httpx.Response(200, content=body)))
    assert "invalid JSON" in str(raised.value)
    assert raised.value.__cause__ is None


def test_the_http_client_ignores_proxy_settings_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from robofleet_fleet_agent.agent.tools.backend.backend_client import create_http_client

    # A proxy in the environment must never see the caller's token.
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example.net:3128")

    async def scenario() -> None:
        async with create_http_client("http://127.0.0.1:3000") as http:
            assert http.trust_env is False

    asyncio.run(scenario())

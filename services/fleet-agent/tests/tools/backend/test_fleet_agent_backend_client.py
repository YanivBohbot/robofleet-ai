"""The backend adapter's error mapping: 401 vs 403, and no raw exception escapes (no network)."""

import asyncio

import httpx
import pytest

from robofleet_fleet_agent.tools.backend.backend_client import (
    BackendAuthError,
    BackendClient,
    BackendError,
    BackendForbiddenError,
    BackendUnavailableError,
    create_http_client,
)


def _call(handler: httpx.MockTransport) -> None:
    async def scenario() -> None:
        async with create_http_client("http://127.0.0.1:3000", handler) as http:
            await BackendClient(http).validate_token(token="t", correlation_id="c")

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, BackendAuthError), (403, BackendForbiddenError), (500, BackendUnavailableError)],
)
def test_statuses_map_to_distinct_errors(status: int, expected: type[BackendError]) -> None:
    with pytest.raises(expected):
        _call(httpx.MockTransport(lambda request: httpx.Response(status)))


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
    from robofleet_fleet_agent.tools.backend.backend_client import create_http_client

    # A proxy in the environment must never see the caller's token.
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example.net:3128")

    async def scenario() -> None:
        async with create_http_client("http://127.0.0.1:3000") as http:
            assert http.trust_env is False

    asyncio.run(scenario())

"""Registration client tests, against httpx.MockTransport (no backend)."""

import asyncio
import io
import json
import logging
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from simulator_fakes import TOKEN, FakeBackend, robot_body

from robofleet_simulator.logs import LOGGER_NAME, configure_logging
from robofleet_simulator.registration import (
    SIM_CAPABILITIES,
    ApiCredentials,
    RegisteredRobot,
    RegistrationError,
    RetryPolicy,
    RobotConflictError,
    RobotRegistration,
    register_robots,
    registrations_from_scenario,
)
from robofleet_simulator.scenario import load_scenario

SCENARIO = Path(__file__).resolve().parents[1] / "scenarios" / "warehouse-1.yaml"
BASE_URL = "http://backend.test"
PASSWORD = "test-only-simulator-pw"
CORRELATION_ID = "0194d1c0-5e00-7000-8000-0000000000aa"
CREDENTIALS = ApiCredentials(email="simulator@robofleet.local", password=PASSWORD)


def _register(
    backend: FakeBackend,
    robots: list[RobotRegistration] | None = None,
    sleeps: list[float] | None = None,
    base_url: str = BASE_URL,
) -> list[RegisteredRobot]:
    async def fake_sleep(seconds: float) -> None:
        if sleeps is not None:
            sleeps.append(seconds)

    async def scenario() -> list[RegisteredRobot]:
        async with httpx.AsyncClient(
            base_url=base_url, transport=httpx.MockTransport(backend.handler)
        ) as client:
            return await register_robots(
                client,
                CREDENTIALS,
                robots if robots is not None else _scenario_robots(),
                correlation_id=CORRELATION_ID,
                retry=RetryPolicy(max_attempts=4, base_delay_s=0.5, max_delay_s=4.0),
                sleep=fake_sleep,
            )

    return asyncio.run(scenario())


def _scenario_robots() -> list[RobotRegistration]:
    return registrations_from_scenario(load_scenario(SCENARIO))


def _problem(status: int, title: str, **extra: Any) -> httpx.Response:
    return httpx.Response(
        status,
        json={"type": "about:blank", "title": title, "status": status, **extra},
        headers={"content-type": "application/problem+json"},
    )


def test_registrations_come_from_the_scenario() -> None:
    robots = _scenario_robots()
    assert [r.robot_id for r in robots] == [f"rbt-sim-amr-000{i}" for i in range(1, 6)]
    assert robots[0].body() == {
        "serial_number": "SIM-AMR-0001",
        "model": "sim-amr-v1",
        "site_id": "warehouse-1",
        "capabilities": sorted(SIM_CAPABILITIES),
    }


def test_a_robot_id_that_does_not_derive_from_the_serial_is_refused() -> None:
    scenario = load_scenario(SCENARIO)
    robots = list(scenario.robots)
    robots[0] = robots[0].model_copy(update={"robot_id": "rbt-other"})
    with pytest.raises(RegistrationError, match="rbt-other"):
        registrations_from_scenario(scenario.model_copy(update={"robots": robots}))


def test_new_robots_are_created_after_a_single_login() -> None:
    backend = FakeBackend()
    result = _register(backend)

    assert result == [RegisteredRobot(f"rbt-sim-amr-000{i}", created=True) for i in range(1, 6)]
    [login] = backend.calls("/api/v1/auth/login")
    assert json.loads(login.content) == {"email": CREDENTIALS.email, "password": PASSWORD}
    posts = backend.calls("/api/v1/robots")
    assert len(posts) == 5
    for post in posts:
        assert post.method == "POST"
        assert post.headers["authorization"] == f"Bearer {TOKEN}"
        assert post.headers["x-correlation-id"] == CORRELATION_ID
        assert set(json.loads(post.content)) == {
            "serial_number",
            "model",
            "site_id",
            "capabilities",
        }


def test_already_registered_robots_return_200_and_are_accepted() -> None:
    def existing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=robot_body(request))

    backend = FakeBackend(robot_replies=[existing] * 5)
    result = _register(backend)
    assert all(not robot.created for robot in result)
    assert len(result) == 5


def test_a_conflict_stops_the_run_with_the_differing_fields() -> None:
    backend = FakeBackend(
        robot_replies=[
            _problem(
                409,
                "Conflict",
                detail="robot rbt-sim-amr-0001 is registered with different attributes",
                errors=[{"field": "model", "message": "differs from the registered robot"}],
            )
        ]
    )
    with pytest.raises(RobotConflictError, match=r"rbt-sim-amr-0001.*model"):
        _register(backend)
    assert len(backend.calls("/api/v1/robots")) == 1  # no retry, no further robots


def test_a_mismatching_robot_id_in_the_response_fails_loudly() -> None:
    def wrong_id(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={**robot_body(request), "robot_id": "rbt-somebody-else"})

    with pytest.raises(RegistrationError, match="rbt-somebody-else"):
        _register(FakeBackend(robot_replies=[wrong_id]))


def test_a_response_without_a_robot_id_fails_loudly() -> None:
    with pytest.raises(RegistrationError, match="unexpected response"):
        _register(FakeBackend(robot_replies=[httpx.Response(201, json={"id": 1})]))


def test_5xx_429_and_transport_errors_are_retried_with_backoff_then_succeed() -> None:
    backend = FakeBackend(
        robot_replies=[
            _problem(503, "Service Unavailable"),
            _problem(429, "Too Many Requests"),
            httpx.ReadTimeout("timed out"),
        ]
    )
    sleeps: list[float] = []
    result = _register(backend, sleeps=sleeps)

    assert len(result) == 5
    assert len(backend.calls("/api/v1/auth/login")) == 1  # never re-login while retrying
    assert len(backend.calls("/api/v1/robots")) == 5 + 3
    assert sleeps == [0.5, 1.0, 2.0]


def test_retry_after_is_honoured_but_capped() -> None:
    backend = FakeBackend(
        robot_replies=[
            httpx.Response(429, headers={"retry-after": "3"}),
            httpx.Response(429, headers={"retry-after": "3600"}),
        ]
    )
    sleeps: list[float] = []
    _register(backend, sleeps=sleeps)
    assert sleeps == [3.0, 4.0]


def test_retries_are_bounded() -> None:
    backend = FakeBackend(robot_replies=[_problem(500, "Internal Server Error")] * 10)
    with pytest.raises(RegistrationError, match="500"):
        _register(backend)
    assert len(backend.calls("/api/v1/robots")) == 4  # max_attempts


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_other_4xx_are_not_retried(status: int) -> None:
    backend = FakeBackend(robot_replies=[_problem(status, "Nope")])
    with pytest.raises(RegistrationError, match=str(status)):
        _register(backend)
    assert len(backend.calls("/api/v1/robots")) == 1


def test_login_401_fails_without_retry_and_never_leaks_the_password() -> None:
    backend = FakeBackend(login_replies=[_problem(401, "Unauthorized")])
    with pytest.raises(RegistrationError) as caught:
        _register(backend)
    assert "401" in str(caught.value)
    assert "SIM_API_PASSWORD" in str(caught.value)
    assert PASSWORD not in str(caught.value)
    assert len(backend.calls("/api/v1/auth/login")) == 1
    assert backend.calls("/api/v1/robots") == []


def test_login_429_is_not_retried() -> None:
    backend = FakeBackend(login_replies=[_problem(429, "Too Many Requests")])
    with pytest.raises(RegistrationError, match="429"):
        _register(backend)
    assert len(backend.calls("/api/v1/auth/login")) == 1


def test_login_is_retried_only_while_the_backend_is_unreachable() -> None:
    backend = FakeBackend(
        login_replies=[httpx.ConnectError("refused"), httpx.ConnectError("refused")]
    )
    sleeps: list[float] = []
    assert len(_register(backend, sleeps=sleeps)) == 5
    assert len(backend.calls("/api/v1/auth/login")) == 3
    assert sleeps == [0.5, 1.0]


def test_an_unreachable_backend_gives_a_clear_error() -> None:
    backend = FakeBackend(login_replies=[httpx.ConnectError("refused")] * 10)
    with pytest.raises(RegistrationError, match=r"backend\.test"):
        _register(backend)
    assert len(backend.calls("/api/v1/auth/login")) == 4


def test_credentials_and_token_never_appear_in_reprs() -> None:
    assert PASSWORD not in repr(CREDENTIALS)


# --- security review follow-up (L1, L2, L4, L6, I1) --------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        httpx.ReadTimeout("timed out"),
        httpx.WriteError("broken pipe"),
        httpx.RemoteProtocolError("server disconnected"),
    ],
)
def test_login_is_not_retried_once_the_request_may_have_reached_the_backend(
    error: Exception,
) -> None:
    # Such a request may have been counted by the shared 5/min/IP login throttle.
    backend = FakeBackend(login_replies=[error, FakeBackend._token()])
    with pytest.raises(RegistrationError, match=type(error).__name__):
        _register(backend)
    assert len(backend.calls("/api/v1/auth/login")) == 1
    assert backend.calls("/api/v1/robots") == []


def test_login_retries_a_connect_timeout() -> None:
    backend = FakeBackend(login_replies=[httpx.ConnectTimeout("syn timed out")])
    sleeps: list[float] = []
    assert len(_register(backend, sleeps=sleeps)) == 5
    assert len(backend.calls("/api/v1/auth/login")) == 2
    assert sleeps == [0.5]


def test_the_unreachable_error_never_shows_userinfo() -> None:
    backend = FakeBackend(login_replies=[httpx.ConnectError("refused")] * 10)
    with pytest.raises(RegistrationError) as caught:
        _register(backend, base_url="http://someone:url-secret@backend.test")
    assert "url-secret" not in str(caught.value)
    assert "someone" not in str(caught.value)
    # Compare the printed origin exactly (a substring check would also accept a longer URL).
    origin = re.search(r"unreachable at (\S+) after", str(caught.value))
    assert origin is not None
    assert origin.group(1) == "http://backend.test"


def test_problem_details_are_neutralised_and_capped() -> None:
    hostile = "line one\nFORGED: robofleet-sim ok\x1b[31m red\x7f"
    backend = FakeBackend(
        robot_replies=[
            _problem(
                409,
                "Conflict",
                detail=hostile,
                errors=[{"field": "model\r\n", "message": "x" * 5000}],
            )
        ]
    )
    with pytest.raises(RobotConflictError) as caught:
        _register(backend)
    message = str(caught.value)
    assert not any(ord(char) < 0x20 or ord(char) == 0x7F for char in message)
    for escaped in (r"\x0a", r"\x0d", r"\x1b", r"\x7f"):
        assert escaped in message
    assert "x" * 201 not in message
    assert len(message) < 1000


def test_a_hostile_robot_id_in_the_response_is_neutralised() -> None:
    def hostile(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={**robot_body(request), "robot_id": "rbt-x\n\x1b[2J"})

    with pytest.raises(RegistrationError) as caught:
        _register(FakeBackend(robot_replies=[hostile]))
    message = str(caught.value)
    assert "\n" not in message
    assert "\x1b" not in message
    assert r"rbt-x\x0a\x1b[2J" in message


@pytest.mark.parametrize("value", ["²", "٣", "1.5", "-1", "Wed, 21 Oct 2026 07:28:00 GMT"])
def test_a_retry_after_that_is_not_ascii_seconds_falls_back_to_backoff(value: str) -> None:
    # Raw UTF-8 bytes, as a misbehaving server would send them.
    reply = httpx.Response(429, headers=[(b"retry-after", value.encode("utf-8"))])
    backend = FakeBackend(robot_replies=[reply])
    sleeps: list[float] = []
    assert len(_register(backend, sleeps=sleeps)) == 5
    assert sleeps == [0.5]


@pytest.fixture
def captured_logs() -> Iterator[io.StringIO]:
    logger = logging.getLogger(LOGGER_NAME)
    saved = (list(logger.handlers), logger.level, logger.propagate)
    stream = io.StringIO()
    configure_logging(stream, level=logging.DEBUG)
    try:
        yield stream
    finally:
        logger.handlers[:] = saved[0]
        logger.setLevel(saved[1])
        logger.propagate = saved[2]


def test_secrets_never_reach_logs_or_errors(captured_logs: io.StringIO) -> None:
    # Success path, with 429 and 5xx retries on the way.
    _register(
        FakeBackend(
            robot_replies=[
                _problem(429, "Too Many Requests"),
                _problem(503, "Service Unavailable"),
                httpx.ReadTimeout("timed out"),
            ]
        )
    )
    errors: list[str] = []
    # Failure paths: login refused, conflict, retries exhausted, unreachable backend.
    for backend in (
        FakeBackend(login_replies=[_problem(401, "Unauthorized")]),
        FakeBackend(robot_replies=[_problem(409, "Conflict")]),
        FakeBackend(robot_replies=[_problem(500, "Internal Server Error")] * 10),
        FakeBackend(login_replies=[httpx.ConnectError("refused")] * 10),
    ):
        with pytest.raises(RegistrationError) as caught:
            _register(backend)
        errors.append(str(caught.value))
        errors.append(repr(caught.value))

    logs = captured_logs.getvalue()
    # The capture really worked: retries and successes were logged.
    assert "retrying" in logs
    assert "robot registered" in logs
    for text in (logs, *errors):
        assert TOKEN not in text
        assert PASSWORD not in text

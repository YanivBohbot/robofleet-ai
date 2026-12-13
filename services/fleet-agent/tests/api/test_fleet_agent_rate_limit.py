"""The sliding-window limiter and its keys (ported from the LangChain assistant's tests)."""

import base64
import json

import pytest
from fleet_agent_fakes import fake_jwt

from robofleet_fleet_agent.api.rate_limit import (
    RateLimiter,
    caller_key,
    jwt_subject,
    retry_after_header,
    user_key,
)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_the_limit_applies_per_key_and_the_window_slides() -> None:
    clock = _Clock()
    limiter = RateLimiter(2, clock=clock)
    assert limiter.check("a") is None
    assert limiter.check("a") is None
    assert limiter.check("a") == pytest.approx(60.0)
    assert limiter.check("b") is None
    clock.now += 60.0
    assert limiter.check("a") is None


def test_the_key_table_is_bounded() -> None:
    clock = _Clock()
    limiter = RateLimiter(1, clock=clock, max_keys=3)
    for key in ("a", "b", "c", "d"):
        assert limiter.check(key) is None
    assert limiter.check("a") is None  # "a" was evicted, so it starts again


def test_retry_after_is_a_whole_number_of_seconds() -> None:
    assert retry_after_header(0.2) == "1"
    assert retry_after_header(12.1) == "13"


def test_the_caller_key_never_contains_the_token() -> None:
    assert "secret-token" not in caller_key("secret-token")


def _token_with_payload(payload: bytes) -> str:
    encoded = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    return f"eyJhbGciOiJIUzI1NiJ9.{encoded}.c2ln"


@pytest.mark.parametrize("sub", ["4f9a2c1e-0b7d-4f43-9a8e-2b1f3c5d6e7f", "u", "x" * 256])
def test_jwt_subject_decodes_sub(sub: str) -> None:
    assert jwt_subject(fake_jwt(sub)) == sub


@pytest.mark.parametrize(
    "token",
    [
        "not-a-jwt",
        "a.b",
        "a.b.c.d",
        "a..c",
        "a.!!!.c",
        _token_with_payload(b"[1, 2]"),
        _token_with_payload(b'{"role": "ADMIN"}'),
        _token_with_payload(b'{"sub": 42}'),
        _token_with_payload(b'{"sub": ""}'),
        _token_with_payload(json.dumps({"sub": "x" * 257}).encode()),
        _token_with_payload(b"\xff\xfe\x00garbage"),
        _token_with_payload(b"[" * 3000),  # too deep for the json parser: RecursionError
        "a." + "A" * 5000 + ".c",
    ],
)
def test_jwt_subject_returns_none_for_anything_else(token: str) -> None:
    assert jwt_subject(token) is None


def test_user_key_groups_by_sub_and_never_contains_it() -> None:
    same_a, same_b = fake_jwt("user-1", iat=1), fake_jwt("user-1", iat=2)
    assert user_key(same_a) == user_key(same_b)
    assert user_key(same_a) != user_key(fake_jwt("user-2"))
    assert "user-1" not in user_key(same_a)
    assert user_key("opaque-token").startswith("token:")
    assert user_key("opaque-token") != user_key("other-opaque-token")

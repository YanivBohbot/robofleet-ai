"""The sliding-window limiter and its keys."""

import pytest

from robofleet_fleet_agent.api.contract.exception_to_http_error import retry_after_header
from robofleet_fleet_agent.api.security.rate_limits import RateLimiter, caller_key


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

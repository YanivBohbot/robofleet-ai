"""The cache of recently accepted tokens: hashes only, fixed TTL, bounded, and what it changes in
the chat pipeline (real users skip the shared pre-auth bucket; a token refused later is forgotten).
"""

import base64
import json
import re
import time
from typing import Any

import pytest
from fleet_agent_fakes import (
    GOOD_TOKEN,
    OTHER_TOKEN,
    FakeBackend,
    ScriptedModel,
    agent_client,
    auth,
    final_answer,
    tool_call,
)
from strands.types.exceptions import ModelThrottledException

from robofleet_fleet_agent.agents.fleet_assistant import AgentDeadlineExceededError
from robofleet_fleet_agent.api.app import CHAT_PATH
from robofleet_fleet_agent.api.pipeline import chat as chat_step
from robofleet_fleet_agent.api.security.rate_limits import caller_key, jwt_expiry
from robofleet_fleet_agent.api.security.token_cache import VerifiedTokenCache
from robofleet_fleet_agent.context.request_context import FleetRequest
from robofleet_fleet_agent.tools.api.backend_client import BackendAuthError

QUESTION = {"message": "Fleet state?"}


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def _accept(cache: VerifiedTokenCache, key: str, exp: float | None = None) -> None:
    """A backend check that starts and succeeds at once (no discard in between)."""
    cache.add(key, ticket=cache.start_check(), expires_at_epoch_s=exp)


def _jwt(payload: dict[str, object]) -> str:
    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")

    header = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    return f"{header}.{b64(json.dumps(payload).encode())}.{b64(b'test-only-sig')}"


def _token_checks(backend: FakeBackend) -> int:
    return sum(
        1
        for request in backend.requests
        if request.url.path == "/api/v1/robots" and request.url.query == b"limit=1"
    )


# --- the cache on its own -----------------------------------------------------------------------


def test_an_entry_expires_a_fixed_ttl_after_it_was_added_and_a_hit_does_not_extend_it() -> None:
    clock = FakeClock()
    cache = VerifiedTokenCache(60, clock=clock)
    _accept(cache, "h1")
    clock.now += 59
    assert cache.contains("h1")  # a hit...
    clock.now += 1
    assert not cache.contains("h1")  # ...did not push the expiry back
    assert len(cache) == 0


def test_the_cache_is_bounded_and_evicts_the_oldest_first() -> None:
    cache = VerifiedTokenCache(60, clock=FakeClock(), max_entries=3)
    for key in ("h1", "h2", "h3", "h4"):
        _accept(cache, key)
    assert cache.keys() == ["h2", "h3", "h4"]


def test_re_adding_a_token_moves_it_to_the_newest_end() -> None:
    clock = FakeClock()
    cache = VerifiedTokenCache(60, clock=clock, max_entries=2)
    _accept(cache, "h1")
    _accept(cache, "h2")
    _accept(cache, "h1")  # accepted again by the backend: a new TTL, at the newest end
    _accept(cache, "h3")
    assert cache.keys() == ["h1", "h3"]


def test_expired_entries_are_dropped_when_a_new_one_is_added() -> None:
    clock = FakeClock()
    cache = VerifiedTokenCache(60, clock=clock)
    _accept(cache, "h1")
    clock.now += 61
    _accept(cache, "h2")
    assert cache.keys() == ["h2"]


def test_discard_forgets_a_token_and_ttl_0_disables_the_cache() -> None:
    cache = VerifiedTokenCache(60, clock=FakeClock())
    _accept(cache, "h1")
    cache.discard("h1")
    cache.discard("never-added")
    assert not cache.contains("h1")
    disabled = VerifiedTokenCache(0, clock=FakeClock())
    _accept(disabled, "h1")
    assert not disabled.contains("h1")


# --- F3: never trusted past the JWT's own `exp` -------------------------------------------------


def test_a_jwt_exp_sooner_than_the_ttl_shortens_the_entry() -> None:
    clock, wall = FakeClock(), FakeClock()
    wall.now = 1_800_000_000.0
    cache = VerifiedTokenCache(60, clock=clock, wall_clock=wall)
    _accept(cache, "h1", exp=wall.now + 10)
    clock.now += 9
    assert cache.contains("h1")
    clock.now += 1  # 10 s later: the token's own expiry
    assert not cache.contains("h1")


def test_a_jwt_exp_later_than_the_ttl_never_extends_it() -> None:
    clock, wall = FakeClock(), FakeClock()
    wall.now = 1_800_000_000.0
    cache = VerifiedTokenCache(60, clock=clock, wall_clock=wall)
    _accept(cache, "h1", exp=wall.now + 3_600)
    clock.now += 60
    assert not cache.contains("h1")


def test_an_already_expired_jwt_is_not_cached() -> None:
    wall = FakeClock()
    wall.now = 1_800_000_000.0
    cache = VerifiedTokenCache(60, clock=FakeClock(), wall_clock=wall)
    _accept(cache, "h1", exp=wall.now)
    _accept(cache, "h2", exp=wall.now - 5)
    assert len(cache) == 0


def test_a_wall_clock_jump_after_the_add_does_not_stretch_the_entry() -> None:
    clock, wall = FakeClock(), FakeClock()
    wall.now = 1_800_000_000.0
    cache = VerifiedTokenCache(60, clock=clock, wall_clock=wall)
    _accept(cache, "h1", exp=wall.now + 10)
    wall.now -= 3_600  # someone sets the system clock back an hour
    clock.now += 10
    assert not cache.contains("h1")  # only the monotonic clock decides


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"sub": "u1", "exp": 1_800_000_000}, 1_800_000_000.0),
        ({"sub": "u1", "exp": 1_800_000_000.5}, 1_800_000_000.5),
        ({"sub": "u1"}, None),
        ({"sub": "u1", "exp": "1800000000"}, None),
        ({"sub": "u1", "exp": True}, None),
        ({"sub": "u1", "exp": None}, None),
        ({"sub": "u1", "exp": [1]}, None),
    ],
)
def test_jwt_expiry_reads_a_numeric_exp_only(
    payload: dict[str, Any], expected: float | None
) -> None:
    assert jwt_expiry(_jwt(payload)) == expected


@pytest.mark.parametrize(
    "token",
    [
        "not-a-jwt",
        "a.b",
        "a.!!!.c",
        "a." + base64.urlsafe_b64encode(b"[1, 2]").decode().rstrip("=") + ".c",
        # json.loads accepts Infinity and NaN: not a time either.
        "a." + base64.urlsafe_b64encode(b'{"exp": Infinity}').decode().rstrip("=") + ".c",
        "a." + base64.urlsafe_b64encode(b'{"exp": NaN}').decode().rstrip("=") + ".c",
    ],
)
def test_jwt_expiry_ignores_anything_that_is_not_a_jwt_with_a_finite_exp(token: str) -> None:
    assert jwt_expiry(token) is None


# --- F2: a discard during an in-flight check wins --------------------------------------------


def test_an_acceptance_whose_check_started_before_a_discard_is_ignored() -> None:
    cache = VerifiedTokenCache(60, clock=FakeClock())
    ticket = cache.start_check()  # request A asks the backend...
    cache.discard("h1")  # ...request B's run sees the token refused...
    cache.add("h1", ticket=ticket)  # ...then A's (stale) 200 arrives
    assert not cache.contains("h1")


def test_a_check_started_after_the_discard_is_cached_again() -> None:
    cache = VerifiedTokenCache(60, clock=FakeClock())
    cache.discard("h1")
    _accept(cache, "h1")
    assert cache.contains("h1")


def test_a_discard_only_blocks_its_own_digest() -> None:
    cache = VerifiedTokenCache(60, clock=FakeClock())
    ticket = cache.start_check()
    cache.discard("h2")
    cache.add("h1", ticket=ticket)
    assert cache.contains("h1")


def test_the_discard_markers_are_bounded_oldest_first() -> None:
    cache = VerifiedTokenCache(60, clock=FakeClock(), max_entries=2)
    ticket = cache.start_check()
    for key in ("h1", "h2", "h3"):
        cache.discard(key)
    cache.add("h1", ticket=ticket)  # h1's marker was evicted: the documented bound
    cache.add("h3", ticket=ticket)
    assert cache.keys() == ["h1"]


# --- in the pipeline ----------------------------------------------------------------------------


def test_invented_tokens_draining_the_preauth_bucket_do_not_lock_out_a_real_user() -> None:
    backend = FakeBackend()
    model = ScriptedModel(*[[final_answer("ok")] for _ in range(2)])
    with agent_client(backend, model, preauth=2, rate_limit=100) as client:
        first = client.post(CHAT_PATH, json=QUESTION, headers=auth(GOOD_TOKEN))
        # An attacker drains the one shared bucket with made-up tokens...
        flood = [
            client.post(CHAT_PATH, json=QUESTION, headers=auth(f"made-up-{n}")).status_code
            for n in range(3)
        ]
        # ...yet the user whose token the backend accepted a moment ago still gets answers.
        again = client.post(CHAT_PATH, json=QUESTION, headers=auth(GOOD_TOKEN))
        # A real user the backend has not seen yet does wait: the cache is not a bypass.
        newcomer = client.post(CHAT_PATH, json=QUESTION, headers=auth(OTHER_TOKEN))
    assert first.status_code == 200
    assert flood == [401, 429, 429]
    assert again.status_code == 200
    assert newcomer.status_code == 429
    assert _token_checks(backend) == 2  # GOOD once, made-up-0 once; the cache hit asked nothing


def test_a_cached_token_is_checked_again_after_the_ttl() -> None:
    backend = FakeBackend()
    clock = FakeClock()
    model = ScriptedModel(*[[final_answer("ok")] for _ in range(3)])
    with agent_client(backend, model, token_cache_ttl_s=60, clock=clock) as client:
        client.post(CHAT_PATH, json=QUESTION, headers=auth())
        clock.now += 30
        client.post(CHAT_PATH, json=QUESTION, headers=auth())
        assert _token_checks(backend) == 1
        clock.now += 31  # 61 s after the backend accepted it
        backend.tokens.discard(GOOD_TOKEN)  # revoked in the meantime
        response = client.post(CHAT_PATH, json=QUESTION, headers=auth())
    assert response.status_code == 401
    assert _token_checks(backend) == 2


def test_a_token_refused_by_a_tool_is_evicted_so_the_next_request_is_checked_again() -> None:
    backend = FakeBackend()
    model = ScriptedModel(
        [final_answer("ok")],
        [tool_call("get_fleet_live_state")],
        [final_answer("unused")],
    )
    with agent_client(backend, model) as client:
        assert client.post(CHAT_PATH, json=QUESTION, headers=auth()).status_code == 200
        # The token is revoked: the token check would now say 401, and so does any tool call.
        backend.tokens.discard(GOOD_TOKEN)
        backend.refuse_after_token_check = True
        # Cached, so this run starts without asking; its tool call gets the 401.
        during_run = client.post(CHAT_PATH, json=QUESTION, headers=auth())
        checks_before = _token_checks(backend)
        after = client.post(CHAT_PATH, json=QUESTION, headers=auth())
    assert during_run.status_code == 401
    assert during_run.json()["detail"] == "The token was refused."
    assert checks_before == 1
    assert after.status_code == 401  # asked the backend again, not served from the cache
    assert _token_checks(backend) == 2


def test_refused_or_forbidden_tokens_are_never_cached() -> None:
    backend = FakeBackend()
    backend.forbidden_tokens = {OTHER_TOKEN}
    with agent_client(backend, ScriptedModel()) as client:
        for _ in range(2):
            client.post(CHAT_PATH, json=QUESTION, headers=auth("made-up"))
            client.post(CHAT_PATH, json=QUESTION, headers=auth(OTHER_TOKEN))
        cache: VerifiedTokenCache = client.app.state.pipeline.verified_tokens  # type: ignore[attr-defined]
    assert len(cache) == 0
    assert _token_checks(backend) == 4


def test_the_cache_holds_sha256_digests_only() -> None:
    backend = FakeBackend()
    with agent_client(backend, ScriptedModel([final_answer("ok")])) as client:
        client.post(CHAT_PATH, json=QUESTION, headers=auth())
        cache: VerifiedTokenCache = client.app.state.pipeline.verified_tokens  # type: ignore[attr-defined]
    stored = cache.keys()
    assert stored == [caller_key(GOOD_TOKEN)]
    assert all(re.fullmatch(r"[0-9a-f]{64}", key) for key in stored)
    assert GOOD_TOKEN not in repr(stored)


# --- F3 in the pipeline -------------------------------------------------------------------------


def test_an_accepted_jwt_whose_exp_has_passed_is_not_cached() -> None:
    expired = _jwt({"sub": "u1", "exp": int(time.time()) - 5})
    backend = FakeBackend(tokens=(expired,))
    with agent_client(backend, ScriptedModel([final_answer("ok")])) as client:
        assert client.post(CHAT_PATH, json=QUESTION, headers=auth(expired)).status_code == 200
        cache: VerifiedTokenCache = client.app.state.pipeline.verified_tokens  # type: ignore[attr-defined]
    assert len(cache) == 0


def test_an_accepted_jwt_with_a_future_exp_is_cached() -> None:
    fresh = _jwt({"sub": "u1", "exp": int(time.time()) + 3_600})
    backend = FakeBackend(tokens=(fresh,))
    with agent_client(backend, ScriptedModel([final_answer("ok")])) as client:
        assert client.post(CHAT_PATH, json=QUESTION, headers=auth(fresh)).status_code == 200
        cache: VerifiedTokenCache = client.app.state.pipeline.verified_tokens  # type: ignore[attr-defined]
    assert cache.keys() == [caller_key(fresh)]


@pytest.mark.parametrize(
    ("raised", "status"),
    [
        # The tool recorded the 401, then the model failed or the deadline hit before
        # `run_fleet_agent` could re-raise the recorded failure.
        (ModelThrottledException("throttled"), 503),
        (AgentDeadlineExceededError(), 504),
    ],
)
def test_a_401_recorded_by_a_tool_evicts_the_token_even_if_the_run_then_fails_otherwise(
    monkeypatch: pytest.MonkeyPatch, raised: Exception, status: int
) -> None:
    async def run_that_sees_a_401_then_fails(*_: Any, request: FleetRequest, **__: Any) -> Any:
        request.failure = BackendAuthError("401")
        raise raised

    backend = FakeBackend()
    with agent_client(backend, ScriptedModel([final_answer("ok")])) as client:
        assert client.post(CHAT_PATH, json=QUESTION, headers=auth()).status_code == 200
        cache: VerifiedTokenCache = client.app.state.pipeline.verified_tokens  # type: ignore[attr-defined]
        assert cache.contains(caller_key(GOOD_TOKEN))
        monkeypatch.setattr(chat_step, "run_fleet_agent", run_that_sees_a_401_then_fails)
        response = client.post(CHAT_PATH, json=QUESTION, headers=auth())
    assert response.status_code == status
    assert not cache.contains(caller_key(GOOD_TOKEN))


def test_a_403_recorded_nowhere_keeps_the_token_cached() -> None:
    # Documented residual (ADR-0017): a role demoted inside the TTL is not evicted; each tool
    # call still gets the backend's 403, so no data leaks.
    backend = FakeBackend()
    model = ScriptedModel(
        [final_answer("ok")],
        [tool_call("get_fleet_live_state")],
        [final_answer("not allowed")],
    )
    with agent_client(backend, model) as client:
        client.post(CHAT_PATH, json=QUESTION, headers=auth())
        backend.forbidden_tokens = {GOOD_TOKEN}
        response = client.post(CHAT_PATH, json=QUESTION, headers=auth())
        cache: VerifiedTokenCache = client.app.state.pipeline.verified_tokens  # type: ignore[attr-defined]
    assert response.status_code == 200
    assert cache.contains(caller_key(GOOD_TOKEN))

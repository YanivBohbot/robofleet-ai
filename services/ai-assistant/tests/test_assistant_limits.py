"""Cost limits: per-token and per-user buckets, the process-wide LLM cap, the agent-run slots,
and the overall deadline around the body read.

The concurrency tests drive the ASGI app directly (`httpx.ASGITransport`, lifespan entered by
hand) so that several requests really run at once in one event loop.
"""

import asyncio
import io
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from assistant_fakes import (
    GOOD_TOKEN,
    OTHER_TOKEN,
    FakeBackend,
    assistant_client,
    auth,
    fake_jwt,
    final_answer,
    make_app,
    scripted,
)
from fastapi import FastAPI

from robofleet_ai_assistant.api import CHAT_PATH
from robofleet_ai_assistant.logs import configure_logging

CONTROL = {"message": "Stop robot 3 immediately."}  # refused by the pre-check, no LLM
QUESTION = {"message": "Which robot has the lowest battery?"}


def _chat_lines(logs: io.StringIO) -> list[dict[str, Any]]:
    lines = [json.loads(line) for line in logs.getvalue().splitlines() if line.strip()]
    return [line for line in lines if line.get("msg") == "chat request"]


@asynccontextmanager
async def asgi_client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://assistant.test") as c:
            yield c


# --- per-user bucket (JWT `sub`) -----------------------------------------------------------


def test_fake_jwts_are_valid_bearer_tokens_and_distinct() -> None:
    first, second = fake_jwt("user-1", iat=1), fake_jwt("user-1", iat=2)
    assert first != second
    assert "=" not in first + second  # base64url without padding, like a real JWT
    assert first.count(".") == 2


def test_tokens_of_the_same_user_share_one_bucket() -> None:
    first, second = fake_jwt("user-1", iat=1), fake_jwt("user-1", iat=2)
    someone_else = fake_jwt("user-2", iat=1)
    backend = FakeBackend(tokens=(first, second, someone_else))
    logs = io.StringIO()
    with assistant_client(backend, None, rate_limit=1, log_stream=logs) as client:
        ok = client.post(CHAT_PATH, json=CONTROL, headers=auth(first))
        # A fresh token (a new login) of the same user: its own token bucket is empty...
        limited = client.post(CHAT_PATH, json=CONTROL, headers=auth(second))
        other_user = client.post(CHAT_PATH, json=CONTROL, headers=auth(someone_else))
    assert ok.status_code == 200
    assert ok.json()["refused"] is True
    assert limited.status_code == 429
    assert limited.headers["content-type"].startswith("application/problem+json")
    assert int(limited.headers["Retry-After"]) >= 1
    assert other_user.status_code == 200
    # ...and the backend did validate it: the 429 came from the per-user bucket.
    assert backend.paths().count("/api/v1/robots") == 3
    assert [line["outcome"] for line in _chat_lines(logs)] == [
        "refused_precheck",
        "rate_limited_user",
        "refused_precheck",
    ]


def test_tokens_that_are_not_jwts_fall_back_to_one_bucket_per_token() -> None:
    backend = FakeBackend()
    with assistant_client(backend, None, rate_limit=1) as client:
        first = client.post(CHAT_PATH, json=CONTROL, headers=auth(GOOD_TOKEN))
        second = client.post(CHAT_PATH, json=CONTROL, headers=auth(OTHER_TOKEN))
        again = client.post(CHAT_PATH, json=CONTROL, headers=auth(GOOD_TOKEN))
    assert (first.status_code, second.status_code, again.status_code) == (200, 200, 429)


# --- process-wide LLM cap ------------------------------------------------------------------


def test_global_llm_cap_answers_429_and_spares_precheck_refusals() -> None:
    backend = FakeBackend()
    model = scripted(final_answer("Robot 4.", call_id="c1"), final_answer("x", call_id="c2"))
    logs = io.StringIO()
    with assistant_client(backend, model, global_llm=1, log_stream=logs) as client:
        refused = client.post(CHAT_PATH, json=CONTROL, headers=auth(GOOD_TOKEN))
        answered = client.post(CHAT_PATH, json=QUESTION, headers=auth(GOOD_TOKEN))
        # Another caller, with its own fresh buckets: only the process-wide cap applies.
        capped = client.post(CHAT_PATH, json=QUESTION, headers=auth(OTHER_TOKEN))
    assert refused.status_code == 200
    assert refused.json()["refused"] is True  # did not use the only LLM slot
    assert answered.status_code == 200
    assert answered.json()["answer"] == "Robot 4."
    assert capped.status_code == 429
    assert int(capped.headers["Retry-After"]) >= 1
    assert len(model.received) == 1  # the capped request never reached the model
    assert _chat_lines(logs)[-1]["outcome"] == "rate_limited_global"


# --- agent-run slots (semaphore) -------------------------------------------------------------


def _peak_with(max_concurrent: int) -> tuple[int, list[int]]:
    backend = FakeBackend()
    model = scripted(final_answer("a", call_id="c1"), final_answer("b", call_id="c2"), delay_s=0.3)
    configure_logging(stream=io.StringIO())
    app = make_app(backend, model, max_concurrent=max_concurrent)

    async def scenario() -> list[int]:
        async with asgi_client(app) as client:
            responses = await asyncio.gather(
                client.post(CHAT_PATH, json=QUESTION, headers=auth(GOOD_TOKEN)),
                client.post(CHAT_PATH, json=QUESTION, headers=auth(OTHER_TOKEN)),
            )
        return [response.status_code for response in responses]

    statuses = asyncio.run(scenario())
    return model.peak_in_flight, statuses


def test_agent_runs_are_serialized_when_one_slot() -> None:
    peak, statuses = _peak_with(1)
    assert statuses == [200, 200]  # the second request waited for the slot, it did not fail
    assert peak == 1


def test_agent_runs_overlap_when_two_slots() -> None:
    # Control: proves the harness really runs the two requests at once.
    peak, statuses = _peak_with(2)
    assert statuses == [200, 200]
    assert peak == 2


def test_request_waiting_for_a_slot_gets_504_at_the_deadline() -> None:
    backend = FakeBackend()
    model = scripted(final_answer("never"))
    logs = io.StringIO()
    configure_logging(stream=logs)
    app = make_app(backend, model, max_concurrent=1, overall_timeout_s=0.3)

    async def scenario() -> httpx.Response:
        async with asgi_client(app) as client:
            runs: asyncio.Semaphore = app.state.service.runs
            await runs.acquire()  # every slot busy
            try:
                return await client.post(CHAT_PATH, json=QUESTION, headers=auth())
            finally:
                runs.release()

    response = asyncio.run(scenario())
    assert response.status_code == 504
    assert model.received == []
    line = _chat_lines(logs)[-1]
    assert (line["outcome"], line["stage"], line["slot_wait_ms"]) == (
        "timeout",
        "waiting_for_slot",
        None,
    )


def test_request_runs_once_a_slot_frees_up() -> None:
    backend = FakeBackend()
    model = scripted(final_answer("Robot 4."))
    logs = io.StringIO()
    configure_logging(stream=logs)
    app = make_app(backend, model, max_concurrent=1)

    async def scenario() -> httpx.Response:
        async with asgi_client(app) as client:
            runs: asyncio.Semaphore = app.state.service.runs
            await runs.acquire()
            pending = asyncio.create_task(client.post(CHAT_PATH, json=QUESTION, headers=auth()))
            await asyncio.sleep(0.2)
            assert not pending.done()  # queued, not refused
            runs.release()
            return await pending

    response = asyncio.run(scenario())
    assert response.status_code == 200
    assert response.json()["answer"] == "Robot 4."
    assert _chat_lines(logs)[-1]["slot_wait_ms"] >= 100


# --- the body is read inside the deadline -----------------------------------------------------


def test_slow_drip_body_is_cut_by_the_overall_deadline() -> None:
    backend = FakeBackend()
    model = scripted(final_answer("never"))
    configure_logging(stream=io.StringIO())
    app = make_app(backend, model, overall_timeout_s=0.3)

    async def drip() -> AsyncIterator[bytes]:
        yield b'{"message": "'
        await asyncio.sleep(10)
        yield b'hello"}'

    async def scenario() -> tuple[httpx.Response, float]:
        async with asgi_client(app) as client:
            started = time.perf_counter()
            response = await client.post(
                CHAT_PATH,
                content=drip(),
                headers={**auth(), "Content-Type": "application/json"},
            )
            return response, time.perf_counter() - started

    response, elapsed_s = asyncio.run(scenario())
    assert response.status_code == 504
    assert elapsed_s < 3
    assert backend.requests == []  # never reached the token check
    assert model.received == []

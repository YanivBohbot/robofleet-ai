"""The streamed run's resources: a client that leaves cancels the run through its
`cancel_signal`; on every exit path the user's lock and the agent slot are released, the LLM
budget is counted once, and the memory snapshot is saved once per run.

`TestClient` cannot drop a connection mid-stream, so these tests call the ASGI app directly,
inside its lifespan, with their own `receive` and `send`: ASGI spec 2.3 (what uvicorn 0.58
sends: Starlette listens for `http.disconnect`) and 2.4 (Starlette notices only when a `send`
fails). Scripted model, fake backend, memory in a temporary directory: no network, no AWS.
"""

import asyncio
import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fleet_agent_fakes import (
    FakeBackend,
    FakeWorkOrderStore,
    ScriptedModel,
    agent_client,
    fake_jwt,
    final_answer,
    make_app,
    tool_call,
)
from starlette.types import Message
from strands.storage import LocalFileStorage
from strands.types.exceptions import ModelThrottledException

from robofleet_fleet_agent.api.app import CHAT_PATH, CHAT_STREAM_PATH
from robofleet_fleet_agent.api.pipeline.chat_pipeline import ChatPipeline
from robofleet_fleet_agent.config.json_logs import configure_logging

ALICE = fake_jwt("alice")
QUESTION = json.dumps({"message": "Which robot has the lowest battery?"}).encode()
PROPOSAL = {"robot_id": "rbt-sim-amr-0005", "summary": "Inspect the motor.", "priority": "high"}


def scope(spec_version: str) -> dict[str, Any]:
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": CHAT_STREAM_PATH,
        "raw_path": CHAT_STREAM_PATH.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(QUESTION)).encode()),
            (b"authorization", f"Bearer {ALICE}".encode()),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8100),
    }


async def leave_early(app: FastAPI, spec_version: str) -> list[Message]:
    """POST to the stream route and leave: at the response start (2.3) or at the first body
    chunk, whose `send` fails like a closed socket (2.4)."""
    sent: list[Message] = []
    started = asyncio.Event()
    body_given = False

    async def receive() -> Message:
        nonlocal body_given
        if not body_given:
            body_given = True
            return {"type": "http.request", "body": QUESTION, "more_body": False}
        await started.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body" and spec_version == "2.4":
            raise OSError("connection reset by peer")
        sent.append(message)
        if message["type"] == "http.response.start":
            started.set()

    # 2.4: Starlette raises `ClientDisconnect` once its send failed; the response catches it.
    await app(scope(spec_version), receive, send)
    return sent


def count_snapshot_writes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every write of a user's latest snapshot (strands 1.70.0 `LocalFileStorage`)."""
    writes: list[str] = []
    original = LocalFileStorage.write

    async def write(self: LocalFileStorage, key: str, data: bytes) -> None:
        if "latest" in key:
            writes.append(key)
        await original(self, key, data)

    monkeypatch.setattr(LocalFileStorage, "write", write)
    return writes


@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
def test_a_disconnect_cancels_the_run_and_frees_the_user_and_the_slot(
    spec_version: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writes = count_snapshot_writes(monkeypatch)
    logs = io.StringIO()
    configure_logging(stream=logs)
    model = ScriptedModel(
        [tool_call("get_fleet_live_state")],
        [final_answer("never shown")],
        [final_answer("Robot 4.")],
        delay_s=0.3,
    )
    app = make_app(FakeBackend(tokens=(ALICE,)), model, max_concurrent=1, memory_dir=str(tmp_path))

    async def scenario() -> tuple[list[Message], int, bool, bool, httpx.Response]:
        async with app.router.lifespan_context(app):
            sent = await leave_early(app, spec_version)
            # `app(...)` returned: the response waited for the run's task to end.
            pipeline: ChatPipeline = app.state.pipeline
            assert pipeline.memory is not None
            user_locked = pipeline.memory.hold("alice").locked()
            slot_taken = pipeline.runs.locked()
            stream_writes = len(writes)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                follow_up = await asyncio.wait_for(
                    client.post(
                        CHAT_PATH,
                        content=QUESTION,
                        headers={"Authorization": f"Bearer {ALICE}"},
                    ),
                    timeout=5,
                )
            return sent, stream_writes, user_locked, slot_taken, follow_up

    sent, stream_writes, user_locked, slot_taken, follow_up = asyncio.run(scenario())
    assert sent[0]["status"] == 200
    assert not user_locked
    assert not slot_taken
    assert stream_writes == 1  # the cancelled run's snapshot, saved once
    assert follow_up.status_code == 200  # same user, one slot: both were released
    lines = [json.loads(line) for line in logs.getvalue().splitlines()]
    streamed = [line for line in lines if line["msg"] == "chat stream request"]
    assert len(streamed) == 1
    assert streamed[0]["outcome"] == "client_disconnected"
    assert streamed[0]["stop_reason"] == "cancelled"
    assert not [line for line in lines if line["msg"] == "unexpected error"]


def test_the_snapshot_is_saved_once_for_an_answer_and_for_a_proposal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writes = count_snapshot_writes(monkeypatch)
    model = ScriptedModel(
        [tool_call("get_fleet_live_state")],
        [final_answer("Robot 4.")],
        [tool_call("propose_maintenance", PROPOSAL)],
    )
    app = make_app(
        FakeBackend(tokens=(ALICE,), role="MAINTENANCE_ENGINEER"),
        model,
        memory_dir=str(tmp_path),
        work_orders=FakeWorkOrderStore(),
    )

    async def scenario() -> tuple[list[int], list[str]]:
        counts: list[int] = []
        bodies: list[str] = []
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                for _ in range(2):
                    before = len(writes)
                    response = await client.post(
                        CHAT_STREAM_PATH,
                        content=QUESTION,
                        headers={"Authorization": f"Bearer {ALICE}"},
                    )
                    counts.append(len(writes) - before)
                    bodies.append(response.text)
        return counts, bodies

    counts, bodies = asyncio.run(scenario())
    assert counts == [1, 1]
    assert '"answer": "Robot 4."' in bodies[0]
    assert '"needs_approval"' in bodies[1]


def _backend(*, refuse: bool = False, down: bool = False) -> FakeBackend:
    backend = FakeBackend(tokens=(ALICE,))
    backend.refuse_after_token_check = refuse  # a 401 during the tool
    backend.down_after_token_check = down  # an outage during the tool
    return backend


LIVE = [tool_call("get_fleet_live_state")]
EXIT_PATHS: dict[str, tuple[FakeBackend, ScriptedModel, dict[str, Any]]] = {
    "answered": (_backend(), ScriptedModel(LIVE, [final_answer("Robot 4.")]), {}),
    "limit": (_backend(), ScriptedModel(*[LIVE] * 9), {}),
    "model_error": (_backend(), ScriptedModel(error=ModelThrottledException("slow down")), {}),
    "deadline": (_backend(), ScriptedModel([final_answer("late")], delay_s=3.0), {"timeout": 2.5}),
    "token_refused": (_backend(refuse=True), ScriptedModel(LIVE, [final_answer("x")]), {}),
    "backend_down": (_backend(down=True), ScriptedModel(LIVE, [final_answer("x")]), {}),
}


@pytest.mark.parametrize("path", list(EXIT_PATHS))
def test_every_exit_path_frees_the_user_and_the_slot(path: str, tmp_path: Path) -> None:
    backend, model, extra = EXIT_PATHS[path]
    logs = io.StringIO()
    options: dict[str, Any] = {"overall_timeout_s": extra.get("timeout", 30.0)}
    with agent_client(
        backend, model, log_stream=logs, max_concurrent=1, memory_dir=str(tmp_path), **options
    ) as client:
        response = client.post(
            CHAT_STREAM_PATH, content=QUESTION, headers={"Authorization": f"Bearer {ALICE}"}
        )
        pipeline: ChatPipeline = client.app.state.pipeline  # type: ignore[attr-defined]
        assert pipeline.memory is not None
        assert not pipeline.memory.hold("alice").locked()
        assert not pipeline.runs.locked()
    assert response.status_code == 200
    lines = [json.loads(line) for line in logs.getvalue().splitlines()]
    assert len([line for line in lines if line["msg"] == "chat stream request"]) == 1


@pytest.mark.parametrize(("refuse", "status"), [(True, 401), (False, 503)])
def test_a_backend_failure_during_a_tool_is_the_json_routes_problem(
    refuse: bool, status: int
) -> None:
    def script() -> ScriptedModel:
        return ScriptedModel(LIVE, [final_answer("made up")])

    answers = []
    for route in (CHAT_PATH, CHAT_STREAM_PATH):
        backend = _backend(refuse=refuse, down=not refuse)
        with agent_client(backend, script()) as client:
            answers.append(
                client.post(route, content=QUESTION, headers={"Authorization": f"Bearer {ALICE}"})
            )
    chat, stream = answers
    assert chat.status_code == status
    events = [chunk.split("\n") for chunk in stream.text.split("\n\n") if chunk]
    names = [lines[0] for lines in events]
    datas = [json.loads(lines[1].removeprefix("data: ")) for lines in events]
    assert names == ["event: tool", "event: tool", "event: final"]
    assert [data.get("status") for data in datas[:2]] == ["started", "failed"]
    problem = datas[2]["problem"]
    assert datas[2]["status"] == "error"
    assert {k: v for k, v in problem.items() if k not in ("instance", "correlation_id")} == {
        k: v for k, v in chat.json().items() if k not in ("instance", "correlation_id")
    }


def test_the_llm_budget_is_counted_once_per_streamed_run() -> None:
    model = ScriptedModel([final_answer("ok")], [final_answer("ok")])
    with agent_client(FakeBackend(tokens=(ALICE,)), model, global_llm=1) as client:
        headers = {"Authorization": f"Bearer {ALICE}"}
        first = client.post(CHAT_STREAM_PATH, content=QUESTION, headers=headers)
        second = client.post(CHAT_PATH, content=QUESTION, headers=headers)
    assert first.status_code == 200
    assert second.status_code == 429  # as after a /chat run: the unit is spent, not refunded


def test_a_route_cancelled_before_the_stream_opens_still_frees_everything(
    tmp_path: Path,
) -> None:
    logs = io.StringIO()
    configure_logging(stream=logs)
    model = ScriptedModel([final_answer("never shown")], [final_answer("never shown")])
    app = make_app(FakeBackend(tokens=(ALICE,)), model, max_concurrent=1, memory_dir=str(tmp_path))

    async def receive() -> Message:
        if not body_sent.is_set():
            body_sent.set()
            return {"type": "http.request", "body": QUESTION, "more_body": False}
        await asyncio.Event().wait()  # the client never says anything else
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        raise AssertionError("nothing is sent: the route is cancelled before any response")

    body_sent = asyncio.Event()

    async def scenario() -> tuple[bool, bool, int]:
        async with app.router.lifespan_context(app):
            pipeline: ChatPipeline = app.state.pipeline
            assert pipeline.memory is not None
            user_lock = pipeline.memory.hold("alice")
            await user_lock.acquire()  # another request of Alice's: this one waits (pre-stream)
            route = asyncio.create_task(app(scope("2.3"), receive, send))
            await asyncio.sleep(0.2)
            assert len(app.state.stream_tasks) == 1  # held by the app, not only by the route
            route.cancel()  # e.g. the server shutting down
            with pytest.raises(asyncio.CancelledError):
                await route
            user_lock.release()
            await asyncio.wait(set(app.state.stream_tasks), timeout=5)
            return user_lock.locked(), pipeline.runs.locked(), len(app.state.stream_tasks)

    user_locked, slot_taken, still_running = asyncio.run(scenario())
    assert (user_locked, slot_taken, still_running) == (False, False, 0)
    lines = [json.loads(line) for line in logs.getvalue().splitlines()]
    streamed = [line for line in lines if line["msg"] == "chat stream request"]
    assert len(streamed) == 1
    assert streamed[0]["outcome"] == "client_disconnected"

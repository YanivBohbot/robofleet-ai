"""Review fixes of the streamed run: what reaches Strands, what the stream may show, shutdown.

- A progress handler that raises never leaves Strands' generator suspended: the snapshot is
  saved before the run returns, so before the caller releases the user's lock.
- The progress allow-list is the run's own tool list: a token without a `sub` gets no proposal
  tool, so a `propose_maintenance` call is never shown as progress.
- A run cancelled while its tools run leaves a memory Bedrock accepts on the next question.
- At shutdown the running streamed runs are cancelled and awaited before the clients close.

Scripted model, fake backend, memory in a temporary directory: no network, no AWS.
"""

import asyncio
import itertools
import json
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from fleet_agent_fakes import (
    GOOD_TOKEN,
    FakeBackend,
    FakeMaintenanceStore,
    FakeTelemetrySource,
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

from robofleet_fleet_agent.agents.create_agent import build_remembering_agent
from robofleet_fleet_agent.agents.run_agent import run_fleet_agent
from robofleet_fleet_agent.api.app import CHAT_STREAM_PATH
from robofleet_fleet_agent.api.pipeline.chat_stream import LiveRun, drain_streams
from robofleet_fleet_agent.context.request_context import FleetRequest
from robofleet_fleet_agent.memory.conversation_memory import ConversationMemory
from robofleet_fleet_agent.tools.backend.backend_client import BackendClient, create_http_client

ALICE = fake_jwt("alice")
QUESTION = json.dumps({"message": "Which robot has the lowest battery?"}).encode()
PROPOSAL = {"robot_id": "rbt-sim-amr-0005", "summary": "Inspect the motor.", "priority": "high"}


class ProgressError(Exception):
    """Raised by a test's progress handler."""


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


async def remembered_run(
    model: ScriptedModel,
    memory: ConversationMemory,
    *,
    on_event: Any = None,
    cancel_signal: threading.Event | None = None,
) -> None:
    """One agent run for Alice with her memory on, as the chat pipeline would make it."""
    backend = FakeBackend(tokens=(ALICE,))
    async with create_http_client("http://127.0.0.1:3000", backend.transport) as http:
        request = FleetRequest(
            backend=BackendClient(http),
            token=ALICE,
            correlation_id="00000000-0000-4000-8000-000000000001",
            maintenance=FakeMaintenanceStore(),
            telemetry=FakeTelemetrySource(),
        )
        await run_fleet_agent(
            model,
            message="Which robot has the lowest battery?",
            history=[],
            request=request,
            deadline_s=10.0,
            session_manager=memory.session_manager("alice"),
            on_event=on_event,
            cancel_signal=cancel_signal,
        )


def test_a_raising_progress_handler_saves_the_snapshot_before_the_run_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writes = count_snapshot_writes(monkeypatch)
    memory = ConversationMemory(str(tmp_path))
    model = ScriptedModel([final_answer("Robot 4.")])

    def on_event(event: Mapping[str, Any]) -> None:
        raise ProgressError()

    async def scenario() -> int:
        with pytest.raises(ProgressError):
            await remembered_run(model, memory, on_event=on_event)
        return len(writes)  # read at once: no later finalizer has had a chance to run

    assert asyncio.run(scenario()) == 1


def test_the_streams_progress_handler_never_raises() -> None:
    live = LiveRun()
    live.allow(frozenset({"get_fleet_live_state"}))
    live.on_event({"message": {"role": "assistant", "content": [{"toolUse": None}]}})  # bad shape
    live.on_event({"message": "not a message"})
    assert live.queue.qsize() == 1  # only OPENED: the broken event was dropped and logged


def _tool_events(body: str) -> list[dict[str, Any]]:
    events = [chunk.split("\n") for chunk in body.split("\n\n") if chunk]
    return [
        json.loads(lines[1].removeprefix("data: ")) for lines in events if lines[0] == "event: tool"
    ]


@pytest.mark.parametrize(("token", "shown"), [(ALICE, True), (GOOD_TOKEN, False)])
def test_the_progress_shows_the_proposal_tool_only_when_the_run_was_given_it(
    token: str, shown: bool, tmp_path: Path
) -> None:
    model = ScriptedModel(
        [tool_call("propose_maintenance", PROPOSAL)], [final_answer("No proposal.")]
    )
    with agent_client(
        FakeBackend(tokens=(token,)),
        model,
        memory_dir=str(tmp_path),
        work_orders=FakeWorkOrderStore(),
    ) as client:
        response = client.post(
            CHAT_STREAM_PATH, content=QUESTION, headers={"Authorization": f"Bearer {token}"}
        )
    assert response.status_code == 200
    names = [event["name"] for event in _tool_events(response.text)]
    # No `sub` (GOOD_TOKEN): no memory, so no proposal tool; the guard cancels the call.
    assert ("propose_maintenance" in names) is shown


def _turn(message: Mapping[str, Any]) -> dict[str, Any]:
    """A message as Bedrock gets it (Strands also keeps an internal `tracking_id`)."""
    return {"role": message["role"], "content": message["content"]}


def test_a_run_cancelled_during_its_tools_leaves_a_memory_bedrock_accepts(tmp_path: Path) -> None:
    memory = ConversationMemory(str(tmp_path))
    cancel = threading.Event()

    def on_event(event: Mapping[str, Any]) -> None:
        message = event.get("message")
        if isinstance(message, Mapping) and any("toolUse" in b for b in message["content"]):
            cancel.set()  # the client leaves once the tools were asked for (before they ran)

    first = ScriptedModel([tool_call("get_fleet_live_state")], [final_answer("never shown")])
    follow_up = ScriptedModel([final_answer("Robot 4.")])

    async def scenario() -> list[dict[str, Any]]:
        await remembered_run(first, memory, on_event=on_event, cancel_signal=cancel)
        restored = await build_remembering_agent(follow_up, memory.session_manager("alice"))
        messages = [_turn(m) for m in json.loads(json.dumps(restored.messages, default=str))]
        await remembered_run(follow_up, memory)
        sent = [_turn(m) for m in follow_up.calls[0]["messages"]]
        assert sent[: len(messages)] == messages  # what was restored is what the model gets
        return sent

    sent = asyncio.run(scenario())
    uses = [b["toolUse"]["toolUseId"] for m in sent for b in m["content"] if "toolUse" in b]
    results = [
        b["toolResult"]["toolUseId"] for m in sent for b in m["content"] if "toolResult" in b
    ]
    assert uses
    assert sorted(uses) == sorted(results)  # every toolUse has its toolResult
    for before, after in itertools.pairwise(sent):
        both_user = before["role"] == after["role"] == "user"
        texts = [all("text" in b for b in m["content"]) for m in (before, after)]
        assert not (both_user and all(texts))  # never two user text turns in a row


def test_shutdown_cancels_and_awaits_the_running_streams(tmp_path: Path) -> None:
    model = ScriptedModel([final_answer("late")], [final_answer("late")], delay_s=0.5)
    app = make_app(FakeBackend(tokens=(ALICE,)), model, memory_dir=str(tmp_path))
    sent: list[Message] = []

    async def receive() -> Message:
        if not given.is_set():
            given.set()
            return {"type": "http.request", "body": QUESTION, "more_body": False}
        await asyncio.Event().wait()  # the client stays
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)
        opened.set()  # the response started: the run is under way

    given = asyncio.Event()
    opened = asyncio.Event()

    async def scenario() -> tuple[int, bool]:
        scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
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
        async with app.router.lifespan_context(app):
            route = asyncio.create_task(app(scope, receive, send))
            await asyncio.wait_for(opened.wait(), timeout=5)
            signals = list(app.state.stream_tasks.values())
        # The lifespan's `finally` ran: the stream was asked to stop and awaited.
        left = len(app.state.stream_tasks)
        await asyncio.wait_for(route, timeout=5)
        return left, all(signal.is_set() for signal in signals)

    left, signalled = asyncio.run(scenario())
    assert (left, signalled) == (0, True)
    assert sent[0]["status"] == 200


def test_drain_streams_gives_up_after_its_timeout() -> None:
    async def scenario() -> tuple[bool, bool]:
        cancel = threading.Event()
        stuck = asyncio.create_task(asyncio.sleep(10))  # a run that ignores its signal
        await drain_streams({stuck: cancel}, timeout_s=0.05)
        done = stuck.done()
        stuck.cancel()
        return cancel.is_set(), done

    assert asyncio.run(scenario()) == (True, False)


def test_drain_streams_with_nothing_running_returns_at_once() -> None:
    async def scenario() -> None:
        await asyncio.wait_for(drain_streams({}), timeout=0.5)

    asyncio.run(scenario())

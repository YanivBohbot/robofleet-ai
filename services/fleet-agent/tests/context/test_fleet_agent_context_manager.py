"""Which messages the model receives when a conversation is longer than the window (ADR-0019).

Everything goes through the real app: the agent is built and restored again for each request. The
scripted model accepts any history, so `assert_valid_history` checks what Amazon Bedrock asks for.
"""

import asyncio
import json
import warnings
from pathlib import Path
from typing import Any

import pytest
from fleet_agent_fakes import (
    FakeBackend,
    FakeTelemetrySource,
    FakeWorkOrderStore,
    ScriptedModel,
    agent_client,
    fake_jwt,
    final_answer,
    tool_call,
)
from strands import Agent
from strands.agent.conversation_manager import SlidingWindowConversationManager
from strands.session import SnapshotSessionManager
from strands.storage import LocalFileStorage
from strands.types.content import Message, Messages
from strands.types.exceptions import ContextWindowOverflowException

from robofleet_fleet_agent.agents.build_agent import AGENT_ID, build_fleet_agent
from robofleet_fleet_agent.context.request_context import INVOCATION_STATE_KEY, FleetRequest
from robofleet_fleet_agent.memory.conversation_memory import ConversationMemory
from robofleet_fleet_agent.memory.session_ids import session_id, user_hash
from robofleet_fleet_agent.tools.backend.backend_client import BackendClient, create_http_client
from robofleet_fleet_agent.tools.sql.propose_maintenance import propose_maintenance

ALICE = fake_jwt("alice")
HEADERS = {"Authorization": f"Bearer {ALICE}"}
RECENT = 20  # MEMORY_RECENT_MESSAGES, written out: changing the constant must be a choice
MARKER = "[Dropped: earlier messages"
LIVE = [tool_call("get_robot_live_state", {"robot_id": "rbt-sim-amr-0001"})]
DONE = [final_answer("Done.")]
PROPOSE = [
    tool_call(
        "propose_maintenance",
        {"robot_id": "rbt-sim-amr-0005", "summary": "Runs hot.", "priority": "high"},
    )
]


def ask(client: Any, message: str) -> Any:
    return client.post("/assistant/v1/chat", json={"message": message}, headers=HEADERS)


def decide(client: Any, interrupt_id: str, decision: str) -> Any:
    body = {"interrupt_id": interrupt_id, "decision": decision}
    return client.post("/assistant/v1/chat/approve", json=body, headers=HEADERS)


def alice_backend() -> FakeBackend:
    backend = FakeBackend(tokens=(ALICE,))
    backend.roles = {ALICE: "MAINTENANCE_ENGINEER"}
    return backend


def fill_the_window(client: Any, model: ScriptedModel, questions: int = 6) -> None:
    """Six questions with one tool call each: 36 messages without trimming."""
    for number in range(questions):
        model.responses = [LIVE, DONE]
        assert ask(client, f"Question {number}?").status_code == 200


def ids(message: dict[str, Any], kind: str) -> list[str]:
    return [block[kind]["toolUseId"] for block in message["content"] if kind in block]


def texts(message: dict[str, Any]) -> list[str]:
    return [block["text"] for block in message["content"] if "text" in block]


def markers(call: dict[str, Any]) -> int:
    return json.dumps(call["messages"]).count(MARKER)


def assert_valid_history(call: dict[str, Any]) -> None:
    """Roles alternate from a user message to a user message, a user message never mixes tool
    results with text, and each tool use is answered in the next message, and only there."""
    messages = call["messages"]
    assert [m["role"] for m in messages] == (["user", "assistant"] * len(messages))[: len(messages)]
    assert messages[-1]["role"] == "user"
    asked: list[str] = []
    for message in messages:
        assert ids(message, "toolResult") == asked
        assert not (asked and texts(message))
        asked = ids(message, "toolUse")
    assert asked == []


# --- a long conversation ----------------------------------------------------------------------


def test_a_long_conversation_stays_bounded_and_valid(tmp_path: Path) -> None:
    model = ScriptedModel()
    with agent_client(
        alice_backend(), model, memory_dir=str(tmp_path), rate_limit=50, global_llm=200
    ) as client:
        for number in range(12):
            start = len(model.calls)
            model.responses = [LIVE, LIVE, DONE]
            assert ask(client, f"Question {number}?").status_code == 200
            calls = model.calls[start:]
            assert len(calls) == 3
            for call in calls:
                assert_valid_history(call)
                assert texts(call["messages"][0])[0] == "Question 0?"
                asked = [m for m in call["messages"] if f"Question {number}?" in texts(m)]
                assert len(asked) == 1
            # The question is a message of its own, so it still gets its note (turn_context.py).
            assert "<turn_note>" in json.dumps(calls[0]["messages"][-1]) or number == 0

    sizes = [len(call["messages"]) for call in model.calls]
    assert max(sizes) == RECENT + 1  # the first message, then the 20 most recent
    trimmed = [call for call in model.calls if markers(call)]
    assert len(trimmed) > 20
    assert {markers(call) for call in trimmed} == {1}  # replaced each time, never piled up
    assert {len(call["messages"]) for call in trimmed} == {RECENT + 1}


def test_a_failed_question_is_forgotten_when_the_window_is_full(tmp_path: Path) -> None:
    model = ScriptedModel()
    with agent_client(alice_backend(), model, memory_dir=str(tmp_path), rate_limit=50) as client:
        fill_the_window(client, model)
        model.first_errors = [ValueError("model down")]
        assert ask(client, "Lost?").status_code >= 500
        model.responses = [DONE]
        assert ask(client, "Next?").status_code == 200
    assert_valid_history(model.calls[-1])
    assert "Lost?" not in json.dumps(model.calls[-1]["messages"])


def test_the_question_stays_when_its_own_tool_calls_fill_the_window(tmp_path: Path) -> None:
    # One run cannot do it (8 turns): the limits start again when an approved proposal resumes.
    model = ScriptedModel()
    store = FakeWorkOrderStore()
    with agent_client(
        alice_backend(), model, memory_dir=str(tmp_path), rate_limit=50, work_orders=store
    ) as client:
        fill_the_window(client, model, questions=2)
        model.responses = [*[LIVE] * 5, PROPOSE]
        proposal = ask(client, "Check robot 1, then robot 5?").json()["needs_approval"]
        start = len(model.calls)
        model.responses = [*[LIVE] * 5, DONE]
        assert decide(client, proposal["interrupt_id"], "approve").status_code == 200
        assert len(store.orders) == 1
        resumed = model.calls[start:]
        model.responses = [DONE]
        assert ask(client, "And now?").status_code == 200

    assert len(resumed) == 6
    for call in resumed:
        assert_valid_history(call)
        assert "Check robot 1, then robot 5?" in json.dumps(call["messages"])
    # The first message, a marker, the question, then the 20 most recent.
    last = resumed[-1]["messages"]
    assert len(last) == RECENT + 3
    assert texts(last[0])[0] == "Question 0?"
    assert texts(last[2]) == ["Check robot 1, then robot 5?"]
    assert markers(resumed[-1]) == 2  # one before the question, one after it
    # The next question is the one to keep: back to the normal size.
    assert_valid_history(model.calls[-1])
    assert len(model.calls[-1]["messages"]) == RECENT + 1
    assert markers(model.calls[-1]) == 1


def test_without_the_memory_the_last_40_messages_are_kept() -> None:
    history: Messages = []
    for number in range(30):
        history.append(Message(role="user", content=[{"text": f"q{number}"}]))
        history.append(Message(role="assistant", content=[{"text": f"a{number}"}]))
    model = ScriptedModel(DONE)
    asyncio.run(run_once(build_fleet_agent(model, history), "Now?"))
    assert_valid_history(model.calls[0])
    assert len(model.calls[0]["messages"]) == 40 + 1


async def run_once(agent: Agent, question: str, store: FakeWorkOrderStore | None = None) -> None:
    async with create_http_client("http://127.0.0.1:3000", alice_backend().transport) as http:
        request = FleetRequest(
            backend=BackendClient(http),
            token=ALICE,
            correlation_id="00000000-0000-4000-8000-000000000004",
            maintenance=None,
            telemetry=FakeTelemetrySource(),
            work_orders=store,
            user_hash=user_hash("alice"),
        )
        await agent.invoke_async(question, invocation_state={INVOCATION_STATE_KEY: request})


# --- the model says the context is too long ---------------------------------------------------


def test_an_overflow_with_nothing_to_remove_is_a_503_after_one_call(tmp_path: Path) -> None:
    model = ScriptedModel(error=ContextWindowOverflowException("too long"))
    with agent_client(alice_backend(), model, memory_dir=str(tmp_path)) as client:
        assert ask(client, "Too long?").status_code == 503
    assert len(model.calls) == 1


def test_an_overflow_is_retried_three_times_with_fewer_messages(tmp_path: Path) -> None:
    model = ScriptedModel()
    with agent_client(alice_backend(), model, memory_dir=str(tmp_path), rate_limit=50) as client:
        fill_the_window(client, model)
        start = len(model.calls)
        model.error = ContextWindowOverflowException("too long")
        assert ask(client, "Too long?").status_code == 503
        attempts = model.calls[start:]
        model.error = None
        model.responses = [DONE]
        assert ask(client, "Better?").status_code == 200  # the memory still works

    sizes = [len(call["messages"]) for call in attempts]
    assert len(sizes) == 1 + 3
    assert sizes == sorted(set(sizes), reverse=True)  # smaller each time
    for call in [*attempts, model.calls[-1]]:
        assert_valid_history(call)
    assert all("Too long?" in json.dumps(call["messages"]) for call in attempts)


def test_the_deadline_stops_the_overflow_retries(tmp_path: Path) -> None:
    model = ScriptedModel()
    with agent_client(
        alice_backend(), model, memory_dir=str(tmp_path), rate_limit=50, overall_timeout_s=2.5
    ) as client:
        fill_the_window(client, model)
        start = len(model.calls)
        model.error = ContextWindowOverflowException("too long")
        model.delay_s = 0.4  # the agent's own deadline is 0.5 s
        assert ask(client, "Too long?").status_code == 504
    assert len(model.calls) - start < 1 + 3


# --- a memory saved before the change ---------------------------------------------------------


def old_session_id() -> str:
    return "u-" + session_id("alice").removeprefix("u2-")


def save_old_session(memory: Path, model: ScriptedModel, question: str) -> tuple[Path, str | None]:
    """A real snapshot of the previous version: its file, and the id of its pending proposal."""
    with pytest.warns(DeprecationWarning, match="conversation_manager"):
        agent = Agent(
            model=model,
            tools=[propose_maintenance],
            conversation_manager=SlidingWindowConversationManager(
                window_size=20, should_truncate_results=True
            ),
            callback_handler=None,
            agent_id=AGENT_ID,
            session_manager=SnapshotSessionManager(
                old_session_id(), storage=LocalFileStorage(str(memory))
            ),
        )
    asyncio.run(run_once(agent, question, FakeWorkOrderStore()))
    pending = list(agent.take_snapshot(preset="session").data["interrupt_state"]["interrupts"])
    [file] = memory.rglob("snapshot_latest.json")
    return file, pending[0] if pending else None


def test_an_old_session_is_left_alone_and_the_user_starts_afresh(tmp_path: Path) -> None:
    old_model = ScriptedModel([{"text": "Robot 3 is fine."}])
    file, _ = save_old_session(tmp_path, old_model, "Old question?")
    before = file.read_bytes()
    assert b"SlidingWindowConversationManager" in before

    model = ScriptedModel(DONE)
    with agent_client(alice_backend(), model, memory_dir=str(tmp_path)) as client:
        assert ask(client, "New question?").status_code == 200
    assert len(model.calls[0]["messages"]) == 1
    assert "Old question?" not in model.seen()
    assert file.read_bytes() == before
    assert len(list(tmp_path.rglob("snapshot_latest.json"))) == 2


def test_an_old_pending_proposal_is_unknown_not_an_error(tmp_path: Path) -> None:
    file, interrupt_id = save_old_session(tmp_path, ScriptedModel(PROPOSE), "Robot 5 runs hot?")
    before = file.read_bytes()
    assert interrupt_id is not None
    store = FakeWorkOrderStore()
    with agent_client(
        alice_backend(), ScriptedModel(), memory_dir=str(tmp_path), work_orders=store
    ) as client:
        assert decide(client, interrupt_id, "approve").status_code == 404
    assert store.orders == []
    assert file.read_bytes() == before


def test_an_old_snapshot_cannot_be_loaded_which_is_why_the_id_changed(tmp_path: Path) -> None:
    save_old_session(tmp_path, ScriptedModel([{"text": "Fine."}]), "Old question?")
    old = SnapshotSessionManager(old_session_id(), storage=LocalFileStorage(str(tmp_path)))
    with pytest.raises(ValueError, match="Invalid conversation manager state"):
        build_fleet_agent(ScriptedModel(), [], session_manager=old)


# --- the deprecated parameter is gone ---------------------------------------------------------


@pytest.mark.parametrize("with_memory", [True, False])
def test_building_the_agent_uses_nothing_deprecated(tmp_path: Path, with_memory: bool) -> None:
    memory = ConversationMemory(str(tmp_path)).session_manager("alice") if with_memory else None
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        build_fleet_agent(ScriptedModel(), [], session_manager=memory)

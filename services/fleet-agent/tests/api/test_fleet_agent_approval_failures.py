"""A decision that FAILS before it is applied (ADR-0020, "Fixed defect"): the proposal comes back.

Each test makes a proposal, lets the resumed tool or the run fail, and then checks three things:
the user's memory is what it was before the click, the next decision really runs the tool, and the
model never sees two results for one `toolUseId`. A run that ends NORMALLY without a decision
(access check 403 or 404) still consumes the proposal. Same fakes as `test_fleet_agent_approval.py`.
"""

import asyncio
import io
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from botocore.exceptions import EndpointConnectionError
from fleet_agent_fakes import (
    FakeBackend,
    FakeTelemetrySource,
    FakeWorkOrderStore,
    ScriptedModel,
    agent_client,
    assert_one_result_per_tool_use,
    fake_jwt,
    final_answer,
    tool_call,
)
from strands.storage import LocalFileStorage
from strands.types.exceptions import StorageError

from robofleet_fleet_agent.agents import run_agent
from robofleet_fleet_agent.agents.run_agent import (
    AgentDeadlineExceededError,
    resume_fleet_agent,
    run_fleet_agent,
)
from robofleet_fleet_agent.context.request_context import FleetRequest
from robofleet_fleet_agent.memory.conversation_memory import ConversationMemory
from robofleet_fleet_agent.memory.session_ids import user_hash
from robofleet_fleet_agent.resilience.limits import Deadline
from robofleet_fleet_agent.tools.backend.backend_client import BackendClient, create_http_client

ALICE = fake_jwt("alice")
ROBOT = "rbt-sim-amr-0005"
PROPOSAL = {"robot_id": ROBOT, "summary": "Runs hot: inspect the cooling.", "priority": "high"}
DETAILS = {401: "The token was refused.", 503: "The fleet backend is unavailable."}
BOTH_DECISIONS = pytest.mark.parametrize("decision", ["approve", "reject"])


class AccessCheckBackend(FakeBackend):
    """A backend whose next access checks (`GET /robots/{id}`) end as scripted, then are normal.

    Only that call: the token check and the role check of an approval still succeed."""

    def __init__(self) -> None:
        super().__init__(tokens=(ALICE,))
        self.roles = {ALICE: "MAINTENANCE_ENGINEER"}
        self.next_checks: list[str] = []  # "down", "401", "403", "404" or "hang"

    def __call__(self, request: httpx.Request) -> Any:
        if request.url.path != f"/api/v1/robots/{ROBOT}" or not self.next_checks:
            return super().__call__(request)
        self.requests.append(request)
        ending = self.next_checks.pop(0)
        if ending == "down":
            raise httpx.ConnectError("connection refused", request=request)
        if ending == "hang":
            return self._hang()  # `httpx.MockTransport` awaits a coroutine
        return httpx.Response(int(ending), json={"status": int(ending)})

    @staticmethod
    async def _hang() -> httpx.Response:
        await asyncio.sleep(30)
        raise AssertionError("the overall timeout should have cancelled this request")


class Copilot:
    """Alice at the dashboard: she chats and decides, through the real app."""

    def __init__(self, client: Any, memory_dir: Path) -> None:
        self.client = client
        self.memory_dir = memory_dir

    def ask(self, message: str) -> Any:
        return self._post("/assistant/v1/chat", {"message": message})

    def decide(self, proposal: dict[str, Any], decision: str) -> Any:
        body = {"interrupt_id": proposal["interrupt_id"], "decision": decision}
        return self._post("/assistant/v1/chat/approve", body)

    def propose(self) -> dict[str, Any]:
        proposal: dict[str, Any] = self.ask("Robot 5 runs hot?").json()["needs_approval"]
        return proposal

    def stored_memory(self) -> dict[str, Any]:
        """Her snapshot file, without the time it was written."""
        path = next(self.memory_dir.rglob("snapshot_latest.json"))
        snapshot: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        del snapshot["created_at"]
        return snapshot

    def _post(self, path: str, body: dict[str, Any]) -> Any:
        return self.client.post(path, json=body, headers={"Authorization": f"Bearer {ALICE}"})


@contextmanager
def copilot(
    tmp_path: Path, backend: FakeBackend, model: ScriptedModel, **options: Any
) -> Iterator[Copilot]:
    with agent_client(backend, model, memory_dir=str(tmp_path), **options) as client:
        yield Copilot(client, tmp_path)


def propose() -> list[dict[str, Any]]:
    return [tool_call("propose_maintenance", PROPOSAL)]


def request_log(logs: io.StringIO) -> list[dict[str, Any]]:
    """The log lines of the approval requests."""
    lines = [json.loads(line) for line in logs.getvalue().splitlines()]
    return [line for line in lines if line["msg"] == "approval request"]


def assert_the_decision_can_be_made_again(
    alice: Copilot,
    proposal: dict[str, Any],
    decision: str,
    store: FakeWorkOrderStore,
    model: ScriptedModel,
) -> None:
    """Still pending, then applied exactly once, then gone. The model needs 2 answers left."""
    blocked = alice.ask("And robot 4?")
    assert blocked.status_code == 409
    assert blocked.json()["needs_approval"] == proposal
    assert store.orders == []

    applied = alice.decide(proposal, decision)
    assert applied.status_code == 200
    assert applied.json()["decision_outcome"] == {
        "decision": decision,
        "robot_id": ROBOT,
        "work_order_created": decision == "approve",
    }
    assert len(store.orders) == (1 if decision == "approve" else 0)

    assert alice.decide(proposal, decision).status_code == 404
    assert alice.ask("And robot 4?").status_code == 200  # the remembered history is sent again
    assert_one_result_per_tool_use(model)


# --- a failure before the decision: the proposal is still pending ------------------------------


@BOTH_DECISIONS
@pytest.mark.parametrize(
    ("checks", "statuses"),
    [(["down"], [503]), (["401"], [401]), (["down", "401"], [503, 401])],
    ids=["outage", "token refused", "two failures in a row"],
)
def test_a_failed_access_check_leaves_the_proposal_pending(
    tmp_path: Path, decision: str, checks: list[str], statuses: list[int]
) -> None:
    model = ScriptedModel(propose(), [final_answer("Done.")], [final_answer("Robot 4 is fine.")])
    store = FakeWorkOrderStore()
    backend = AccessCheckBackend()
    with copilot(tmp_path, backend, model, work_orders=store) as alice:
        proposal = alice.propose()
        before = alice.stored_memory()
        # Confirmed when the proposal was made: undoing a failed decision does not lose it, and
        # no decision is remembered.
        assert before["data"]["state"]["fleet"] == {
            "recent_robot_ids": [ROBOT],
            "current_site_id": "warehouse-1",
            "last_decision": None,
            "watchlist_robot_ids": [],
            "watchlist_is_cut": False,
            "trend_minutes": None,
            "preferences": {"answer_length": "normal", "language": "auto"},
        }
        asked = len(backend.robot_checks(ROBOT))
        backend.next_checks = list(checks)
        for number, status in enumerate(statuses, start=1):
            response = alice.decide(proposal, decision)
            assert response.status_code == status
            assert response.json()["detail"] == DETAILS[status]
            assert "decision_outcome" not in response.json()
            # The failure came from the resumed tool, checked once (this tool is never retried).
            assert len(backend.robot_checks(ROBOT)) == asked + number
            assert alice.stored_memory() == before
        assert len(model.calls) == 1  # no failed decision reached the model
        assert_the_decision_can_be_made_again(alice, proposal, decision, store, model)


@BOTH_DECISIONS
def test_a_failed_decision_can_be_made_again_when_the_window_is_full(
    tmp_path: Path, decision: str
) -> None:
    # Old messages are dropped before each model call (ADR-0019): never the proposal.
    robot_4 = tool_call("get_robot_live_state", {"robot_id": "rbt-sim-amr-0004"})
    model = ScriptedModel()
    store = FakeWorkOrderStore()
    backend = AccessCheckBackend()
    with copilot(tmp_path, backend, model, work_orders=store, rate_limit=50) as alice:
        for _ in range(6):
            model.responses = [[robot_4], [final_answer("Robot 4 is fine.")]]
            assert alice.ask("How is robot 4?").status_code == 200
        model.responses = [
            propose(),
            [final_answer("Done.")],
            [final_answer("Robot 4 is fine.")],
        ]
        proposal = alice.propose()
        assert "[Dropped: earlier messages" in json.dumps(model.calls[-1]["messages"])
        before = alice.stored_memory()
        backend.next_checks = ["down"]
        assert alice.decide(proposal, decision).status_code == 503
        assert alice.stored_memory() == before
        assert_the_decision_can_be_made_again(alice, proposal, decision, store, model)


@BOTH_DECISIONS
def test_a_hard_timeout_during_the_access_check_leaves_the_proposal_pending(
    tmp_path: Path, decision: str
) -> None:
    # The overall timeout cancels the whole run (`CancelledError`): a tool that waits for the
    # backend does not see the agent's own, softer deadline.
    model = ScriptedModel(propose(), [final_answer("Done.")], [final_answer("Robot 4 is fine.")])
    store = FakeWorkOrderStore()
    backend = AccessCheckBackend()
    with copilot(tmp_path, backend, model, work_orders=store, overall_timeout_s=2.5) as alice:
        proposal = alice.propose()
        before = alice.stored_memory()
        backend.next_checks = ["hang"]
        assert alice.decide(proposal, decision).status_code == 504
        assert alice.stored_memory() == before
        assert_the_decision_can_be_made_again(alice, proposal, decision, store, model)


@BOTH_DECISIONS
def test_a_deadline_after_a_refused_access_check_leaves_the_proposal_pending(
    tmp_path: Path, decision: str
) -> None:
    # The access check is refused (403: nothing decided) and the model is too slow to say so.
    unused = [final_answer("never shown")]
    model = ScriptedModel(
        propose(), unused, [final_answer("Done.")], [final_answer("Robot 4 is fine.")]
    )
    store = FakeWorkOrderStore()
    backend = AccessCheckBackend()
    with copilot(tmp_path, backend, model, work_orders=store, overall_timeout_s=2.5) as alice:
        proposal = alice.propose()
        before = alice.stored_memory()
        backend.next_checks = ["403"]
        model.delay_s = 1.0  # the agent's deadline is 0.5 s
        assert alice.decide(proposal, decision).status_code == 504
        model.delay_s = 0.0
        assert alice.stored_memory() == before
        assert_the_decision_can_be_made_again(alice, proposal, decision, store, model)


@BOTH_DECISIONS
def test_a_model_error_after_a_refused_access_check_leaves_the_proposal_pending(
    tmp_path: Path, decision: str
) -> None:
    # The only way a model error can come before the decision: a resume runs the tool first, so
    # the model is called without a decision only when the access check answered 403 or 404.
    model = ScriptedModel(propose(), [final_answer("Done.")], [final_answer("Robot 4 is fine.")])
    store = FakeWorkOrderStore()
    backend = AccessCheckBackend()
    with copilot(tmp_path, backend, model, work_orders=store) as alice:
        proposal = alice.propose()
        before = alice.stored_memory()
        backend.next_checks = ["403"]
        model.error = EndpointConnectionError(endpoint_url="https://bedrock")
        assert alice.decide(proposal, decision).status_code == 503
        model.error = None
        assert alice.stored_memory() == before
        assert_the_decision_can_be_made_again(alice, proposal, decision, store, model)


def test_a_deadline_before_the_tool_starts_leaves_the_proposal_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Strands skips the tool and records "Tool execution cancelled" as its result. Rare: the
    # deadline is at least 0.1 s and the tool starts at once, so it takes a stalled event loop.
    # The stall is played by a deadline that is already over when the run starts.
    model = ScriptedModel(propose(), [final_answer("Created.")])
    store = FakeWorkOrderStore()
    backend = AccessCheckBackend()
    manager = ConversationMemory(str(tmp_path)).session_manager("alice")

    def already_over(deadline: Deadline) -> Deadline:
        deadline._fire()
        return deadline

    async def scenario() -> None:
        async with create_http_client("http://127.0.0.1:3000", backend.transport) as http:

            def request() -> FleetRequest:
                return FleetRequest(
                    backend=BackendClient(http),
                    token=ALICE,
                    correlation_id="00000000-0000-4000-8000-000000000003",
                    maintenance=None,
                    telemetry=FakeTelemetrySource(),
                    work_orders=store,
                    user_hash=user_hash("alice"),
                    may_approve=True,
                )

            first = await run_fleet_agent(
                model,
                message="Robot 5 runs hot?",
                history=[],
                request=request(),
                deadline_s=10,
                session_manager=manager,
            )
            assert first.approval is not None
            approval_id = first.approval.id

            async def approve() -> FleetRequest:
                resumed = request()
                await resume_fleet_agent(
                    model,
                    interrupt_id=approval_id,
                    approve=True,
                    request=resumed,
                    deadline_s=10,
                    session_manager=manager,
                )
                return resumed

            asked = len(backend.robot_checks(ROBOT))
            with monkeypatch.context() as patch:
                patch.setattr(Deadline, "__enter__", already_over)
                with pytest.raises(AgentDeadlineExceededError):
                    await approve()
            assert len(backend.robot_checks(ROBOT)) == asked  # the tool never started
            applied = await approve()
            assert applied.decision is not None
            assert applied.decision.work_order_created is True

    asyncio.run(scenario())
    assert len(store.orders) == 1
    assert_one_result_per_tool_use(model)


# --- a normal end without a decision: the proposal is consumed ---------------------------------


@BOTH_DECISIONS
@pytest.mark.parametrize("refusal", ["403", "404"])
def test_a_refused_access_check_consumes_the_proposal(
    tmp_path: Path, decision: str, refusal: str
) -> None:
    # Restoring it would trap the user: a reject runs the same check, and chat answers 409.
    model = ScriptedModel(
        propose(), [final_answer("Robot 5 is not available.")], [final_answer("Robot 4 is fine.")]
    )
    store = FakeWorkOrderStore()
    backend = AccessCheckBackend()
    logs = io.StringIO()
    with copilot(tmp_path, backend, model, work_orders=store, log_stream=logs) as alice:
        proposal = alice.propose()
        backend.next_checks = [refusal]
        response = alice.decide(proposal, decision)
        again = alice.decide(proposal, decision)
        chat = alice.ask("And robot 4?")

    assert response.status_code == 200
    assert response.json()["answer"] == "Robot 5 is not available."
    assert "decision_outcome" not in response.json()
    assert again.status_code == 404
    assert chat.status_code == 200
    assert store.orders == []
    assert_one_result_per_tool_use(model)
    line = request_log(logs)[0]
    assert (line["status"], line["outcome"]) == (200, "decision_not_applied")
    assert line["decision"] == decision  # what the human asked for is still logged


# --- the restore itself fails ------------------------------------------------------------------


def test_a_failed_restore_is_logged_and_does_not_hide_the_first_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = ScriptedModel(propose(), [final_answer("unused")])
    store = FakeWorkOrderStore()
    backend = AccessCheckBackend()
    logs = io.StringIO()
    writes: list[str] = []
    real_write = LocalFileStorage.write

    async def second_write_fails(self: LocalFileStorage, key: str, data: bytes) -> None:
        writes.append(key)
        if len(writes) == 2:  # 1: Strands' own save after the run, 2: ours
            raise StorageError("disk full: secret-path")
        await real_write(self, key, data)

    def token_checks() -> int:
        return len([r for r in backend.requests if r.url.query == b"limit=1"])

    with copilot(tmp_path, backend, model, work_orders=store, log_stream=logs) as alice:
        proposal = alice.propose()
        monkeypatch.setattr(LocalFileStorage, "write", second_write_fails)
        backend.next_checks = ["401"]
        response = alice.decide(proposal, "approve")
        checked = token_checks()
        alice.ask("And robot 4?")

    assert len(writes) == 2
    assert response.status_code == 401  # not 503 "memory unavailable"
    assert response.json()["detail"] == "The token was refused."
    assert token_checks() == checked + 1  # the refused token was forgotten: asked again
    assert store.orders == []
    warnings = [json.loads(line) for line in logs.getvalue().splitlines() if "not restored" in line]
    assert [line["error_class"] for line in warnings] == ["StorageError"]
    assert "secret-path" not in logs.getvalue()


@BOTH_DECISIONS
def test_a_decision_can_be_made_again_when_the_restore_never_happened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: str
) -> None:
    """The file then holds the proposal, still pending, and the tool result of the failed run."""
    model = ScriptedModel(propose(), [final_answer("Not saved.")], [final_answer("Robot 4 is ok.")])
    store = FakeWorkOrderStore()
    backend = AccessCheckBackend()

    async def never_happens(*args: Any) -> None:
        """The process stopped after Strands' own save, before ours."""

    with copilot(tmp_path, backend, model, work_orders=store) as alice:
        proposal = alice.propose()
        with monkeypatch.context() as patch:
            patch.setattr(run_agent, "_restore_memory", never_happens)
            backend.next_checks = ["down"]
            assert alice.decide(proposal, decision).status_code == 503
        assert alice.stored_memory()["data"]["messages"][-1]["role"] == "user"

        assert alice.decide(proposal, decision).status_code == 200
        assert alice.ask("And robot 4?").status_code == 200  # nothing is pending any more
    # Strands replays the error it stored: nothing is decided, a new proposal is needed.
    assert store.orders == []
    for call in model.calls:
        roles = [message["role"] for message in call["messages"]]
        assert roles == (["user", "assistant"] * len(roles))[: len(roles)]
    assert_one_result_per_tool_use(model)


# --- the request log says what was applied ----------------------------------------------------


@pytest.mark.parametrize(
    ("decision", "store_down", "model_fails", "label"),
    [
        ("approve", False, False, "approved"),
        ("approve", True, False, "approved_not_saved"),
        ("reject", False, False, "rejected"),
        ("approve", False, True, "approved_after_error"),
        ("approve", True, True, "approved_not_saved_after_error"),
        ("reject", False, True, "rejected_after_error"),
    ],
)
def test_the_request_log_names_the_applied_decision(
    tmp_path: Path, decision: str, store_down: bool, model_fails: bool, label: str
) -> None:
    model = ScriptedModel(propose(), [final_answer("Done.")])
    store = FakeWorkOrderStore()
    store.down = store_down
    logs = io.StringIO()
    with copilot(
        tmp_path, AccessCheckBackend(), model, work_orders=store, log_stream=logs
    ) as alice:
        proposal = alice.propose()
        if model_fails:
            model.error = EndpointConnectionError(endpoint_url="https://bedrock")
        response = alice.decide(proposal, decision)
    assert response.status_code == 200
    assert response.json()["tools_used"] == ([] if store_down else ["propose_maintenance"])
    assert [line["outcome"] for line in request_log(logs)] == [label]

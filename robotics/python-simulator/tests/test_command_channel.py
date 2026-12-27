"""Command channel tests (ADR-0026), against a real WebSocket server on the loopback."""

import asyncio
import itertools
import json
import logging
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import BaseModel
from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response
from websockets.utils import accept_key

from robofleet_contracts.robot_channel.command_result_v1_schema import RobotCommandResultV1
from robofleet_contracts.robot_channel.hello_v1_schema import RobotHelloV1
from robofleet_contracts.robot_channel.mission_finished_v1_schema import RobotMissionFinishedV1
from robofleet_simulator import command_channel
from robofleet_simulator.command_channel import CHANNEL_PATH, CommandChannel, channel_url
from robofleet_simulator.engine import Simulation
from robofleet_simulator.registration import AccessToken, RegistrationError
from robofleet_simulator.robot import LOW_BATTERY_PCT, MissionStatus, Mode, Robot
from robofleet_simulator.scenario import load_scenario
from robofleet_simulator.sinks import InMemorySink

SCENARIO = Path(__file__).resolve().parents[1] / "scenarios" / "warehouse-1.yaml"
ROBOT, OTHER_ROBOT = "rbt-sim-amr-0001", "rbt-sim-amr-0002"
MISSION, OTHER_MISSION = (f"019b0000-0000-7000-8000-00000000000{n}" for n in (1, 2))
NOW_MS = 1_798_365_600_000  # 2026-12-27T10:00:00Z
IN_TIME, NOW, LATE = "2026-12-27T10:00:02Z", "2026-12-27T10:00:00.000Z", "2026-12-27T09:59:59.999Z"
FAR, NEAR = {"x_m": 30.0, "y_m": 20.0}, {"x_m": 3.0, "y_m": 2.0}
TIMEOUT_S = 10.0  # a test that hangs fails; nothing waits this long
MODELS: dict[str, type[BaseModel]] = {
    "hello": RobotHelloV1,
    "command_result": RobotCommandResultV1,
    "mission_finished": RobotMissionFinishedV1,
}

Json = dict[str, Any]


class Backend:
    """The backend side of the channel. Every message it receives is checked with the contracts."""

    def __init__(self) -> None:
        self.requests: list[Request] = []
        self.refuse_with: int | None = None
        self.close_at_once = False
        self.close_codes: asyncio.Queue[int | None] = asyncio.Queue()
        self._messages: asyncio.Queue[Json] = asyncio.Queue()
        self._connections: asyncio.Queue[ServerConnection] = asyncio.Queue()
        self._connection: ServerConnection | None = None
        self._next_command = 0
        self.server: Server | None = None

    @property
    def url(self) -> str:
        assert self.server is not None
        port = next(iter(self.server.sockets)).getsockname()[1]
        return channel_url(f"http://127.0.0.1:{port}")

    def check_request(self, connection: ServerConnection, request: Request) -> Response | None:
        self.requests.append(request)
        if self.refuse_with is None:
            return None
        return connection.respond(self.refuse_with, "refused")

    async def handle(self, connection: ServerConnection) -> None:
        if self.close_at_once:
            return
        self._connection = connection
        try:
            async for message in connection:
                self._messages.put_nowait(json.loads(message))
        except ConnectionClosed:
            pass
        self.close_codes.put_nowait(connection.close_code)

    async def receive(self, event: str) -> Json:
        message = await asyncio.wait_for(self._messages.get(), TIMEOUT_S)
        assert message["event"] == event, message
        MODELS[event].model_validate_json(json.dumps(message["data"]))
        data = message["data"]
        assert isinstance(data, dict)
        return data

    async def send_raw(self, text: str | bytes) -> None:
        assert self._connection is not None
        await self._connection.send(text)

    async def command(self, type_: str, **changes: Any) -> str:
        """Send a command and return its id."""
        self._next_command += 1
        command = {
            "command_id": f"019b0000-0000-7000-8000-0000000001{self._next_command:02}",
            "robot_id": ROBOT,
            "type": type_,
            "expires_at": IN_TIME,
            "mission_id": None,
            "target": None,
        } | changes
        await self.send_raw(json.dumps({"event": "command", "data": command}))
        return str(command["command_id"])

    async def result_of(self, type_: str, **changes: Any) -> tuple[str, str | None]:
        """Send a command and return (result, reason) of its answer."""
        command_id = await self.command(type_, **changes)
        answer = await self.receive("command_result")
        assert answer["command_id"] == command_id
        return answer["result"], answer["reason"]

    async def close_connection(self) -> None:
        assert self._connection is not None
        await self._connection.close()


ACCEPTED = ("ACCEPTED", None)


class World:
    """The five robots of the scenario, their channel and its backend."""

    def __init__(self, backend: Backend) -> None:
        self.backend = backend
        self.robots = Simulation(load_scenario(SCENARIO), InMemorySink()).robots
        self.robot = self.robots[0]
        self.in_drop: set[str] = set()
        self.now_s = 1000.0  # moves only when the channel sleeps
        self.logins_s: list[float] = []
        self.token_lifetime_s = 900.0
        self.login_error: Exception | None = None
        self.delays: list[float] = []
        self.sleep: Callable[[float], Coroutine[Any, Any, None]] = self._short_sleep
        self.channel = CommandChannel(
            self.robots,
            url=backend.url,
            login=self._login,
            monotonic_s=lambda: self.now_s,
            is_online=lambda robot_id: robot_id not in self.in_drop,
            wall_clock_ms=lambda: NOW_MS,
            sleep=lambda delay_s: self.sleep(delay_s),
        )

    async def _login(self) -> AccessToken:
        self.logins_s.append(self.now_s)
        if self.login_error is not None:
            raise self.login_error
        return AccessToken(f"token-{len(self.logins_s)}", self.token_lifetime_s)

    async def _short_sleep(self, delay_s: float) -> None:
        self.delays.append(delay_s)
        self.now_s += delay_s
        await asyncio.sleep(0)

    def step(self, count: int = 1) -> None:
        """What the engine does at each step."""
        for _ in range(count):
            self.channel.before_step()
            for robot in self.robots:
                robot.step(0.05)

    def step_until_the_mission_ends(self, robot: Robot) -> None:
        for _ in range(2400):
            if robot.mission is None:
                return
            self.step()
        pytest.fail("the mission did not end")


@asynccontextmanager
async def _backend() -> AsyncIterator[Backend]:
    backend = Backend()
    async with serve(
        backend.handle, "127.0.0.1", 0, process_request=backend.check_request
    ) as server:
        backend.server = server
        yield backend


@asynccontextmanager
async def _running(channel: CommandChannel) -> AsyncIterator[None]:
    task = asyncio.create_task(channel.run())
    try:
        yield
        assert not task.done(), "the channel must run until it is cancelled"
    finally:
        task.cancel()
        await asyncio.wait([task])


def _connected(test: Callable[[World], Coroutine[Any, Any, None]]) -> None:
    """Run a test with an open channel, after the first hello."""

    async def main() -> None:
        async with _backend() as backend:
            world = World(backend)
            async with _running(world.channel):
                await backend.receive("hello")
                await test(world)

    asyncio.run(asyncio.wait_for(main(), 4 * TIMEOUT_S))


async def _wait_until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(TIMEOUT_S):
        while not condition():  # noqa: ASYNC110 - polls state of the code under test
            await asyncio.sleep(0.001)


# --- opening ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("api", "expected"),
    [
        ("http://127.0.0.1:3000", "ws://127.0.0.1:3000/api/v1/robot-channel"),
        ("http://[::1]:3000", "ws://[::1]:3000/api/v1/robot-channel"),
        ("https://api.example.test", "wss://api.example.test/api/v1/robot-channel"),
    ],
)
def test_the_url_comes_from_the_api_url(api: str, expected: str) -> None:
    assert channel_url(api) == expected


def test_the_first_message_is_a_hello_with_every_robot() -> None:
    async def main() -> None:
        async with _backend() as backend:
            world = World(backend)
            world.robot.start_mission(UUID(MISSION), 30.0, 20.0)
            world.robots[1].emergency_stop()
            async with _running(world.channel):
                hello = await backend.receive("hello")
            assert hello["robots"][:3] == [
                {
                    "robot_id": ROBOT,
                    "emergency_stopped": False,
                    "active_mission_id": MISSION,
                    "last_mission": None,
                },
                {
                    "robot_id": OTHER_ROBOT,
                    "emergency_stopped": True,
                    "active_mission_id": None,
                    "last_mission": None,
                },
                {
                    "robot_id": "rbt-sim-amr-0003",
                    "emergency_stopped": False,
                    "active_mission_id": None,
                    "last_mission": None,
                },
            ]
            assert len(hello["robots"]) == 5

    asyncio.run(main())


def test_the_token_is_in_the_header_only_and_never_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)

    async def test(world: World) -> None:
        [request] = world.backend.requests
        assert request.headers["Authorization"] == "Bearer token-1"
        assert request.path == CHANNEL_PATH

    _connected(test)
    client_logs = [r.getMessage() for r in caplog.records if r.name != "websockets.server"]
    assert any("command channel open" in line for line in client_logs)
    assert not any("token-1" in line for line in client_logs)


def test_a_proxy_of_the_environment_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")  # nothing listens there
    monkeypatch.setenv("no_proxy", "")

    async def test(world: World) -> None:
        assert world.delays == []

    _connected(test)


def test_a_redirect_is_not_followed() -> None:
    # Another host must not be able to command the robots.
    async def main() -> None:
        async with _backend() as elsewhere, _backend() as backend:

            def redirect(connection: ServerConnection, request: Request) -> Response:
                response = connection.respond(307, "")
                response.headers["Location"] = elsewhere.url
                return response

            async with serve(backend.handle, "127.0.0.1", 0, process_request=redirect) as server:
                backend.server = server
                world = World(backend)
                async with _running(world.channel):
                    await _wait_until(lambda: len(world.delays) >= 2)
            assert elsewhere.requests == []

    asyncio.run(main())


# --- commands -----------------------------------------------------------------------------------


def test_a_mission_is_started_and_its_end_is_reported() -> None:
    async def test(world: World) -> None:
        backend, robot = world.backend, world.robot
        result = await backend.result_of("START_MISSION", mission_id=MISSION, target=FAR)
        assert result == ACCEPTED
        assert robot.mission is not None
        assert robot.mission.target == (30.0, 20.0)

        world.step_until_the_mission_ends(robot)
        world.step(5)
        assert await backend.receive("mission_finished") == {
            "mission_id": MISSION,
            "robot_id": ROBOT,
            "outcome": "COMPLETED",
            "reason": None,
        }
        # Reported once: the next message is the answer to the next command.
        assert await backend.result_of("EMERGENCY_STOP") == ACCEPTED

    _connected(test)


def test_a_cancel_is_answered_before_the_end_of_the_mission() -> None:
    async def test(world: World) -> None:
        backend = world.backend
        await backend.result_of("START_MISSION", mission_id=MISSION, target=FAR)
        assert await backend.result_of("CANCEL_MISSION", mission_id=MISSION) == ACCEPTED
        finished = await backend.receive("mission_finished")
        assert (finished["outcome"], finished["reason"]) == ("CANCELLED", None)

    _connected(test)


def test_an_emergency_stop_is_answered_before_the_failed_mission_and_can_be_reset() -> None:
    async def test(world: World) -> None:
        backend, robot = world.backend, world.robot
        await backend.result_of("START_MISSION", mission_id=MISSION, target=FAR)
        world.step(40)
        assert robot.state.linear_mps > 0
        assert await backend.result_of("EMERGENCY_STOP") == ACCEPTED
        world.step()
        assert robot.state.linear_mps == 0
        finished = await backend.receive("mission_finished")
        assert (finished["outcome"], finished["reason"]) == ("FAILED", "emergency_stop")

        start = {"mission_id": OTHER_MISSION, "target": FAR}
        refused = await backend.result_of("START_MISSION", **start)
        assert refused == ("REJECTED", "emergency_stop_active")
        assert await backend.result_of("RESET_EMERGENCY_STOP") == ACCEPTED
        assert await backend.result_of("START_MISSION", **start) == ACCEPTED

    _connected(test)


def test_a_low_battery_is_reported_as_the_reason() -> None:
    async def test(world: World) -> None:
        await world.backend.result_of("START_MISSION", mission_id=MISSION, target=FAR)
        world.robot.state.battery_pct = LOW_BATTERY_PCT
        world.step(2)
        finished = await world.backend.receive("mission_finished")
        assert (finished["outcome"], finished["reason"]) == ("FAILED", "low_battery")

    _connected(test)


def test_a_mission_that_just_ended_is_reported_before_the_next_answer() -> None:
    async def test(world: World) -> None:
        backend, robot = world.backend, world.robot
        await backend.result_of("START_MISSION", mission_id=MISSION, target=NEAR)
        while robot.mission is not None:  # without before_step: the end is not noticed yet
            robot.step(0.05)
        await backend.command("START_MISSION", mission_id=OTHER_MISSION, target=FAR)
        assert (await backend.receive("mission_finished"))["mission_id"] == MISSION
        assert (await backend.receive("command_result"))["result"] == "ACCEPTED"

    _connected(test)


def test_the_refusal_of_the_robot_is_the_reason() -> None:
    async def test(world: World) -> None:
        backend = world.backend
        outside = {"x_m": 41, "y_m": 3}
        result = await backend.result_of("START_MISSION", mission_id=MISSION, target=outside)
        assert result == ("REJECTED", "outside_warehouse")
        result = await backend.result_of("CANCEL_MISSION", mission_id=MISSION)
        assert result == ("REJECTED", "unknown_mission")
        world.robot.state.mode = Mode.CHARGING
        result = await backend.result_of("START_MISSION", mission_id=MISSION, target=FAR)
        assert result == ("REJECTED", "charging_or_returning")

    _connected(test)


def test_an_unknown_robot_is_rejected() -> None:
    async def test(world: World) -> None:
        result = await world.backend.result_of("EMERGENCY_STOP", robot_id="rbt-nobody")
        assert result == ("REJECTED", "unknown_robot")

    _connected(test)


@pytest.mark.parametrize(
    ("type_", "details"),
    [
        ("START_MISSION", {"mission_id": MISSION}),
        ("START_MISSION", {"target": FAR}),
        ("CANCEL_MISSION", {}),
        ("CANCEL_MISSION", {"mission_id": MISSION, "target": FAR}),
        ("EMERGENCY_STOP", {"mission_id": MISSION}),
        ("RESET_EMERGENCY_STOP", {"target": FAR}),
    ],
)
def test_a_wrong_combination_is_an_invalid_command(type_: str, details: Json) -> None:
    async def test(world: World) -> None:
        assert await world.backend.result_of(type_, **details) == ("REJECTED", "invalid_command")
        assert world.robot.mission is None
        assert not world.robot.safety.emergency_stopped

    _connected(test)


def test_an_expired_command_is_not_executed() -> None:
    async def test(world: World) -> None:
        backend, robot = world.backend, world.robot
        start = {"mission_id": MISSION, "target": FAR}
        result = await backend.result_of("START_MISSION", expires_at=LATE, **start)
        assert result == ("REJECTED", "expired")
        assert robot.mission is None
        robot.emergency_stop()
        result = await backend.result_of("RESET_EMERGENCY_STOP", expires_at=LATE)
        assert result == ("REJECTED", "expired")
        assert robot.safety.emergency_stopped
        # expires_at itself is still in time.
        assert await backend.result_of("RESET_EMERGENCY_STOP", expires_at=NOW) == ACCEPTED

    _connected(test)


def test_a_late_emergency_stop_is_executed() -> None:
    async def test(world: World) -> None:
        assert await world.backend.result_of("EMERGENCY_STOP", expires_at=LATE) == ACCEPTED
        assert world.robot.safety.emergency_stopped

    _connected(test)


def test_a_repeated_command_gets_the_same_answer_and_is_not_executed_again() -> None:
    async def test(world: World) -> None:
        backend, robot = world.backend, world.robot
        stop_id = await backend.command("EMERGENCY_STOP")
        first = await backend.receive("command_result")
        await backend.result_of("RESET_EMERGENCY_STOP")
        await backend.command("EMERGENCY_STOP", command_id=stop_id)
        assert await backend.receive("command_result") == first
        assert not robot.safety.emergency_stopped

        # A rejection is repeated too, even when the robot could accept now.
        start = {"mission_id": MISSION, "target": FAR}
        robot.emergency_stop()
        start_id = await backend.command("START_MISSION", **start)
        rejected = await backend.receive("command_result")
        robot.reset_emergency_stop()
        await backend.command("START_MISSION", command_id=start_id, **start)
        assert await backend.receive("command_result") == rejected
        assert robot.mission is None

    _connected(test)


def test_only_the_last_commands_are_remembered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(command_channel, "REMEMBERED_COMMANDS", 2)

    async def test(world: World) -> None:
        backend, robot = world.backend, world.robot
        first_id = await backend.command("EMERGENCY_STOP")
        await backend.receive("command_result")
        for _ in range(2):
            await backend.result_of("RESET_EMERGENCY_STOP")
        await backend.command("EMERGENCY_STOP", command_id=first_id)
        await backend.receive("command_result")
        assert robot.safety.emergency_stopped  # forgotten, so executed

    _connected(test)


def test_a_mission_that_ended_is_not_started_again() -> None:
    async def test(world: World) -> None:
        backend = world.backend
        start = {"mission_id": MISSION, "target": FAR}
        assert await backend.result_of("START_MISSION", **start) == ACCEPTED
        # Still active: sent again in a new command, it goes on.
        assert await backend.result_of("START_MISSION", **start) == ACCEPTED
        await backend.result_of("CANCEL_MISSION", mission_id=MISSION)
        await backend.receive("mission_finished")
        for robot_id in (ROBOT, OTHER_ROBOT):
            result = await backend.result_of("START_MISSION", robot_id=robot_id, **start)
            assert result == ("REJECTED", "invalid_command")
        assert world.robot.mission is None

    _connected(test)


COMMAND = {
    "command_id": "019b0000-0000-7000-8000-000000000999",
    "robot_id": ROBOT,
    "type": "EMERGENCY_STOP",
    "expires_at": IN_TIME,
    "mission_id": None,
    "target": None,
}


@pytest.mark.parametrize(
    "text",
    [
        "secret-content",
        b"\xff\xfe secret-content",
        '["secret-content"]',
        json.dumps({"event": "secret-content", "data": COMMAND}),
        json.dumps({"event": "command"}),
        json.dumps({"event": "command", "data": COMMAND | {"mission_id": "secret-content"}}),
        json.dumps({"event": "command", "data": COMMAND | {"expires_at": "2026-02-30T10:00:00Z"}}),
    ],
)
def test_an_invalid_message_closes_the_connection_and_is_not_logged(
    text: str | bytes, caplog: pytest.LogCaptureFixture
) -> None:
    async def test(world: World) -> None:
        await world.backend.send_raw(text)
        assert await asyncio.wait_for(world.backend.close_codes.get(), TIMEOUT_S) == 1008
        await world.backend.receive("hello")  # connected again
        assert not world.robot.safety.emergency_stopped

    caplog.set_level(logging.INFO)
    _connected(test)
    logs = [r.getMessage() + str(r.__dict__) for r in caplog.records if "robofleet" in r.name]
    assert any("invalid message" in line for line in logs)
    assert not any("secret-content" in line for line in logs)


# --- reconnection -------------------------------------------------------------------------------


def test_a_new_connection_tells_what_ended_during_the_cut() -> None:
    async def test(world: World) -> None:
        backend, robot = world.backend, world.robot
        reconnect = asyncio.Event()

        async def wait_for_the_test(_: float) -> None:
            await reconnect.wait()

        world.sleep = wait_for_the_test
        await backend.result_of("START_MISSION", mission_id=MISSION, target=FAR)
        await backend.result_of("EMERGENCY_STOP", robot_id=OTHER_ROBOT)
        await backend.close_connection()
        await asyncio.wait_for(backend.close_codes.get(), TIMEOUT_S)

        # Without a backend the robot finishes its mission and the stop holds.
        world.step_until_the_mission_ends(robot)
        assert robot.last_mission is not None
        assert robot.last_mission.status is MissionStatus.COMPLETED
        assert world.robots[1].state.linear_mps == 0

        reconnect.set()
        hello = await backend.receive("hello")
        assert hello["robots"][0]["last_mission"] == {
            "mission_id": MISSION,
            "outcome": "COMPLETED",
            "reason": None,
        }
        assert hello["robots"][1]["emergency_stopped"] is True
        # The hello told it: no mission_finished comes before the next answer.
        world.step(2)
        assert await backend.result_of("EMERGENCY_STOP") == ACCEPTED

    _connected(test)


def _reconnect(prepare: Callable[[World], None], attempts: int) -> World:
    """Let the channel try again until it has waited `attempts` times."""

    async def main() -> World:
        async with _backend() as backend:
            world = World(backend)
            prepare(world)
            async with _running(world.channel):
                await _wait_until(lambda: len(world.delays) >= attempts)
            return world

    return asyncio.run(main())


def _close_at_once(world: World) -> None:
    world.backend.close_at_once = True


def _tokens(world: World) -> list[str]:
    return [r.headers["Authorization"].removeprefix("Bearer ") for r in world.backend.requests]


def test_a_reconnection_reuses_the_token_and_the_wait_grows() -> None:
    world = _reconnect(_close_at_once, attempts=6)
    assert world.delays[:6] == [1.0, 2.0, 5.0, 10.0, 10.0, 10.0]
    assert len(world.logins_s) == 1
    assert set(_tokens(world)) == {"token-1"}


def test_the_wait_starts_again_after_a_lasting_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(command_channel, "LASTING_CONNECTION_S", 0.0)
    assert _reconnect(_close_at_once, attempts=3).delays[:3] == [1.0, 1.0, 1.0]


def test_a_new_login_replaces_a_token_close_to_its_end() -> None:
    def short_token(world: World) -> None:
        _close_at_once(world)
        world.token_lifetime_s = 100.0  # used for 40 s, then too close to its end

    world = _reconnect(short_token, attempts=8)
    # Attempts at 0, 1, 3, 8, 18, 28, 38 and 48 s.
    assert _tokens(world)[:8] == ["token-1"] * 7 + ["token-2"]
    assert world.logins_s[:2] == [1000.0, 1048.0]


def test_a_token_refused_with_401_is_replaced_at_the_login_pace() -> None:
    def refuse(world: World) -> None:
        world.backend.refuse_with = 401

    world = _reconnect(refuse, attempts=4)
    assert world.delays[:4] == [20.0] * 4
    assert _tokens(world)[:4] == ["token-1", "token-2", "token-3", "token-4"]


def test_another_refusal_keeps_the_token() -> None:
    def refuse(world: World) -> None:
        world.backend.refuse_with = 503

    world = _reconnect(refuse, attempts=4)
    assert world.delays[:4] == [1.0, 2.0, 5.0, 10.0]
    assert len(world.logins_s) == 1


def test_a_401_long_after_the_login_is_retried_soon() -> None:
    def refuse_later(world: World) -> None:
        _close_at_once(world)

        async def sleep(delay_s: float) -> None:
            await world._short_sleep(delay_s)
            if world.now_s >= 1030:
                world.backend.refuse_with = 401

        world.sleep = sleep

    world = _reconnect(refuse_later, attempts=8)
    # Refused at 38 s: the last login is old enough, so the next one does not wait for the pace.
    assert world.delays[:7] == [1.0, 2.0, 5.0, 10.0, 10.0, 10.0, 10.0]
    assert world.logins_s[1] == 1048.0


@pytest.mark.parametrize("lifetime_s", [0.0, 65.0, 900.0])
@pytest.mark.parametrize("login_fails", [True, False])
def test_there_are_never_two_logins_within_the_login_pace(
    lifetime_s: float, login_fails: bool
) -> None:
    def prepare(world: World) -> None:
        _close_at_once(world)
        world.token_lifetime_s = lifetime_s
        if login_fails:
            world.login_error = RegistrationError("login failed")

    logins_s = _reconnect(prepare, attempts=12).logins_s
    gaps_s = [after - before for before, after in itertools.pairwise(logins_s)]
    assert all(gap_s >= command_channel.LOGIN_PACE_S for gap_s in gaps_s)
    assert command_channel.LOGIN_PACE_S >= 15


def test_a_silent_connection_is_closed_after_a_few_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    assert command_channel.PING_INTERVAL_S + command_channel.PING_TIMEOUT_S <= 5
    monkeypatch.setattr(command_channel, "PING_INTERVAL_S", 0.02)
    monkeypatch.setattr(command_channel, "PING_TIMEOUT_S", 0.02)
    monkeypatch.setattr(command_channel, "CLOSE_TIMEOUT_S", 0.02)

    async def silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Accepts the WebSocket, then never answers anything, a ping included."""
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
        key = next(li for li in head.split("\r\n") if li.lower().startswith("sec-websocket-key"))
        accept = accept_key(key.split(":")[1].strip())
        writer.write(
            "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n".encode()
        )
        await reader.read()  # until the client gives up
        writer.close()

    async def main() -> None:
        async with _backend() as backend, await asyncio.start_server(silent, "127.0.0.1", 0) as s:
            backend.server = s  # type: ignore[assignment]
            world = World(backend)
            async with _running(world.channel):
                await _wait_until(lambda: len(world.delays) >= 1)

    asyncio.run(main())


def test_cancelling_the_channel_closes_the_connection_cleanly() -> None:
    async def main() -> None:
        async with _backend() as backend:
            world = World(backend)
            async with _running(world.channel):
                await backend.receive("hello")
            assert await asyncio.wait_for(backend.close_codes.get(), TIMEOUT_S) == 1000

    asyncio.run(main())


# --- simulated network drop ---------------------------------------------------------------------


def test_a_robot_in_a_drop_neither_receives_nor_answers() -> None:
    async def test(world: World) -> None:
        backend, robot = world.backend, world.robot
        await backend.result_of("START_MISSION", mission_id=MISSION, target=NEAR)
        world.in_drop.add(ROBOT)
        world.step()
        stop_id = await backend.command("EMERGENCY_STOP")
        # No answer: the next message is the answer of the other robot, on the same connection.
        assert await backend.result_of("EMERGENCY_STOP", robot_id=OTHER_ROBOT) == ACCEPTED
        assert not world.robots[0].safety.emergency_stopped
        world.step_until_the_mission_ends(robot)
        world.step(2)
        assert await backend.result_of("EMERGENCY_STOP", robot_id=OTHER_ROBOT) == ACCEPTED

        world.in_drop.clear()
        world.step()
        hello = await backend.receive("hello")
        assert [r["robot_id"] for r in hello["robots"]] == [ROBOT]
        assert hello["robots"][0]["last_mission"]["mission_id"] == MISSION
        # The command never reached the robot, so a new try is not a repetition.
        await backend.command("EMERGENCY_STOP", command_id=stop_id)
        assert (await backend.receive("command_result"))["result"] == "ACCEPTED"
        assert robot.safety.emergency_stopped
        assert len(backend.requests) == 1

    _connected(test)


def test_a_robot_in_a_drop_is_left_out_of_the_hello_until_it_is_back() -> None:
    async def main() -> None:
        async with _backend() as backend:
            world = World(backend)
            world.in_drop.add(ROBOT)
            world.step()
            async with _running(world.channel):
                hello = await backend.receive("hello")
                assert ROBOT not in [r["robot_id"] for r in hello["robots"]]
                assert len(hello["robots"]) == 4
                world.in_drop.clear()
                world.step()
                hello = await backend.receive("hello")
                assert [r["robot_id"] for r in hello["robots"]] == [ROBOT]

    asyncio.run(main())


def test_no_hello_is_sent_while_every_robot_is_in_a_drop() -> None:
    # The contract asks for at least one robot.
    async def main() -> None:
        async with _backend() as backend:
            world = World(backend)
            world.in_drop.update(r.robot_id for r in world.robots)
            world.step()
            async with _running(world.channel):
                await _wait_until(lambda: len(backend.requests) == 1)
                world.in_drop.remove(OTHER_ROBOT)
                world.step()
                hello = await backend.receive("hello")
                assert [r["robot_id"] for r in hello["robots"]] == [OTHER_ROBOT]

    asyncio.run(main())

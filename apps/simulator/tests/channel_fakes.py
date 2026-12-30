"""A backend and a small simulated world for the tests of the command channel (ADR-0026, ADR-0027).

The backend is a real WebSocket server on the loopback.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

from robofleet_contracts.robot_channel.command_result_v1_schema import RobotCommandResultV1
from robofleet_contracts.robot_channel.driving_state_v1_schema import RobotDrivingStateV1
from robofleet_contracts.robot_channel.hello_v1_schema import RobotHelloV1
from robofleet_contracts.robot_channel.mission_finished_v1_schema import RobotMissionFinishedV1
from robofleet_simulator.command_channel import CommandChannel, channel_url
from robofleet_simulator.engine import Simulation
from robofleet_simulator.event_outputs import InMemorySink
from robofleet_simulator.registration import AccessToken
from robofleet_simulator.robot import Robot
from robofleet_simulator.scenario import load_scenario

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
    "driving_state": RobotDrivingStateV1,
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

    def __init__(self, backend: Backend, dt_ms: int = 50) -> None:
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
            dt_ms=dt_ms,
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
            self.channel.after_step()

    def step_until_the_mission_ends(self, robot: Robot) -> None:
        for _ in range(2400):
            if robot.mission is None:
                return
            self.step()
        pytest.fail("the mission did not end")


@asynccontextmanager
async def open_backend() -> AsyncIterator[Backend]:
    backend = Backend()
    async with serve(
        backend.handle, "127.0.0.1", 0, process_request=backend.check_request
    ) as server:
        backend.server = server
        yield backend


@asynccontextmanager
async def running(channel: CommandChannel) -> AsyncIterator[None]:
    task = asyncio.create_task(channel.run())
    try:
        yield
        assert not task.done(), "the channel must run until it is cancelled"
    finally:
        task.cancel()
        await asyncio.wait([task])


def connected(test: Callable[[World], Coroutine[Any, Any, None]]) -> None:
    """Run a test with an open channel, after the first hello."""

    async def main() -> None:
        async with open_backend() as backend:
            world = World(backend)
            async with running(world.channel):
                await backend.receive("hello")
                await test(world)

    asyncio.run(asyncio.wait_for(main(), 4 * TIMEOUT_S))


async def wait_until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(TIMEOUT_S):
        while not condition():  # noqa: ASYNC110 - polls state of the code under test
            await asyncio.sleep(0.001)

"""Command channel: one WebSocket to the backend for all the robots of this simulator (ADR-0026).

The backend sends commands, and the robots answer and report the end of their missions. Commands
never use Kafka. The simulation never waits for this channel: `before_step` and `after_step` only
put messages in a queue, and commands run on the same event loop, between two steps. Without a
backend the robots go on, an emergency stop holds, and a robot driven by hand stops by itself.

The backend also sends `drive` orders to a robot driven by hand (ADR-0027). They have no answer.

After a cut nothing is sent again: the `hello` of the next connection tells the current state.
The only exception is the end of a driving session, which `hello` does not tell.
"""

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, Field, RootModel
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import InvalidStatus
from websockets.frames import CloseCode

from robofleet_contracts.robot_channel.command_result_v1_schema import Reason
from robofleet_contracts.robot_channel.command_v1_schema import RobotCommandV1, Type
from robofleet_contracts.robot_channel.drive_v1_schema import RobotDriveV1

from .driving_reports import DrivingReports
from .ids import unix_ms
from .logs import get_logger
from .registration import AccessToken, RegistrationError, Sleep
from .robot import Mission, Robot

CHANNEL_PATH = "/api/v1/robot-channel"

# Waits before a new attempt: the robots must be reachable again soon, for an emergency stop.
WAITS_S = (1.0, 2.0, 5.0, 10.0)
LASTING_CONNECTION_S = 60.0  # after a connection this long, the waits start again at the first one

# All the programs of this address share 5 logins per minute, so the channel uses 3 at most.
LOGIN_PACE_S = 20.0
TOKEN_MARGIN_S = 60.0  # a token this close to its end is not used any more

# A dead connection is noticed after at most 5 s.
PING_INTERVAL_S = 2.0
PING_TIMEOUT_S = 3.0
OPEN_TIMEOUT_S = 5.0
CLOSE_TIMEOUT_S = 2.0

# Commands expire after 2 s, so an older one can no longer come back in time.
REMEMBERED_COMMANDS = 256

OpenConnection = Callable[[str, str], AbstractAsyncContextManager[ClientConnection]]

_log = get_logger("command_channel")
# Fixed level: at DEBUG, websockets logs the request headers, and so the token.
_websocket_log = get_logger("command_channel.websocket")
_websocket_log.setLevel(logging.WARNING)


def _with_a_real_expiry[Data: (RobotCommandV1, RobotDriveV1)](data: Data) -> Data:
    datetime.fromisoformat(data.expires_at.root)  # the contract's pattern allows Feb 30
    return data


class _CommandMessage(BaseModel):
    event: Literal["command"]
    data: Annotated[RobotCommandV1, AfterValidator(_with_a_real_expiry)]


class _DriveMessage(BaseModel):
    event: Literal["drive"]
    data: Annotated[RobotDriveV1, AfterValidator(_with_a_real_expiry)]


class _BackendMessage(RootModel[_CommandMessage | _DriveMessage]):
    """Everything the backend may send."""

    root: Annotated[_CommandMessage | _DriveMessage, Field(discriminator="event")]


class _DirectConnection(connect):
    """Never follows a redirect: another host must not command the robots."""

    def process_redirect(self, exc: Exception) -> Exception | str:
        return exc


def channel_url(api_base_url: str) -> str:
    """http becomes ws and https becomes wss. config.py has already checked the host."""
    return "ws" + api_base_url.removeprefix("http") + CHANNEL_PATH


def open_connection(url: str, token: str) -> AbstractAsyncContextManager[ClientConnection]:
    return _DirectConnection(
        url,
        additional_headers={"Authorization": f"Bearer {token}"},
        proxy=None,  # the token only goes where SIM_API_BASE_URL says
        open_timeout=OPEN_TIMEOUT_S,
        ping_interval=PING_INTERVAL_S,
        ping_timeout=PING_TIMEOUT_S,
        close_timeout=CLOSE_TIMEOUT_S,
        logger=_websocket_log,
    )


class CommandChannel:
    def __init__(
        self,
        robots: Sequence[Robot],
        *,
        url: str,
        login: Callable[[], Awaitable[AccessToken]],
        is_online: Callable[[str], bool],
        wall_clock_ms: Callable[[], int],
        dt_ms: int,
        monotonic_s: Callable[[], float] = time.monotonic,
        sleep: Sleep = asyncio.sleep,
        open_connection: OpenConnection = open_connection,
    ) -> None:
        self._robots = {robot.robot_id: robot for robot in robots}
        self._url = url
        self._login = login
        self._is_online = is_online
        self._wall_clock_ms = wall_clock_ms
        self._monotonic_s = monotonic_s
        self._sleep = sleep
        self._open_connection = open_connection
        self._in_drop = {robot_id for robot_id in self._robots if not is_online(robot_id)}
        self._token = ""
        self._token_usable_until_s = 0.0
        self._next_login_s = 0.0
        self._outbox: asyncio.Queue[str] | None = None  # None while there is no connection
        self._reported_missions: dict[str, Mission | None] = {}
        self._answers: dict[UUID, str | None] = {}
        self._started_missions: dict[UUID, None] = {}
        self._started_sessions: dict[UUID, None] = {}
        self._driving = DrivingReports(send=self._send, monotonic_s=monotonic_s, dt_ms=dt_ms)

    async def run(self) -> None:
        """Keep a connection open until this task is cancelled."""
        attempt = 0
        while True:
            started_s = self._monotonic_s()
            try:
                await self._run_one_connection()
                reason = "connection closed"
            except Exception as error:  # nothing here may stop the simulation
                reason = _describe(error)
                if isinstance(error, InvalidStatus) and error.response.status_code == 401:
                    self._token_usable_until_s = 0.0
            if self._monotonic_s() - started_s >= LASTING_CONNECTION_S:
                attempt = 0
            wait_s = self._wait_before(attempt)
            _log.warning(
                "command channel lost", extra={"fields": {"reason": reason, "retry_in_s": wait_s}}
            )
            await self._sleep(wait_s)
            attempt += 1

    def before_step(self) -> None:
        """Called by the engine before each step. It never waits."""
        back = [r for i, r in self._robots.items() if i in self._in_drop and self._is_online(i)]
        self._in_drop = {robot_id for robot_id in self._robots if not self._is_online(robot_id)}
        self._say_hello(back)
        self._report_finished_missions()

    def after_step(self) -> None:
        """Called by the engine after each step. It never waits."""
        self._driving.log_halts()
        self._driving.send_ends(self._reachable_robots())
        self._driving.send_states(self._reachable_robots())

    def _reachable_robots(self) -> list[Robot]:
        """The robots that can send something now."""
        if self._outbox is None:
            return []
        return [robot for robot_id, robot in self._robots.items() if robot_id not in self._in_drop]

    def _wait_before(self, attempt: int) -> float:
        now_s = self._monotonic_s()
        wait_s = WAITS_S[min(attempt, len(WAITS_S) - 1)]
        if now_s + wait_s < self._token_usable_until_s:
            return wait_s
        return max(wait_s, self._next_login_s - now_s)  # this attempt needs a login

    async def _valid_token(self) -> str:
        """The token of the last login while it is usable, because logins are limited."""
        now_s = self._monotonic_s()
        if now_s >= self._token_usable_until_s:
            self._next_login_s = now_s + LOGIN_PACE_S  # a failed login counts too
            token = await self._login()
            self._token = token.value
            self._token_usable_until_s = now_s + token.lifetime_s - TOKEN_MARGIN_S
        return self._token

    async def _run_one_connection(self) -> None:
        token = await self._valid_token()
        async with self._open_connection(self._url, token) as websocket:
            _log.info("command channel open")
            self._outbox = asyncio.Queue()
            self._say_hello([r for i, r in self._robots.items() if i not in self._in_drop])
            sender = asyncio.create_task(_send_all(websocket, self._outbox))
            try:
                await self._receive_messages(websocket)
            except asyncio.CancelledError:
                await websocket.close()  # the end of the run is a normal close, not an error
                raise
            finally:
                self._outbox = None
                sender.cancel()
                await asyncio.wait([sender])

    async def _receive_messages(self, websocket: ClientConnection) -> None:
        async for message in websocket:
            try:
                data = _BackendMessage.model_validate_json(message).root.data
            except ValueError:
                _log.error("invalid message from the backend, closing the connection")
                await websocket.close(CloseCode.POLICY_VIOLATION, "invalid message")
                return
            if data.robot_id.root in self._in_drop:
                continue  # it never reached the robot: no answer, and nothing to remember
            if isinstance(data, RobotDriveV1):
                self._drive(data)
            else:
                self._handle(data)

    def _drive(self, order: RobotDriveV1) -> None:
        """One motion order. A bad or late one is ignored, so the robot stops by itself."""
        robot = self._robots.get(order.robot_id.root)
        if robot is None or self._is_late(order):
            return
        self._driving.log_halts()  # before this order moves the robot again
        session_id = UUID(order.session_id.root)
        if robot.drive(session_id, order.sequence, order.linear_mps, order.angular_radps):
            self._driving.order_accepted(robot)

    def _handle(self, command: RobotCommandV1) -> None:
        # Order: what ended before the command, the answer, then what the command ended.
        self._report_what_ended()
        reason = self._answer(command)
        self._send(
            "command_result",
            {
                "command_id": command.command_id.root,
                "robot_id": command.robot_id.root,
                "result": "ACCEPTED" if reason is None else "REJECTED",
                "reason": reason,
            },
        )
        self._report_what_ended()

    def _report_what_ended(self) -> None:
        self._report_finished_missions()
        self._driving.send_ends(self._reachable_robots())

    def _answer(self, command: RobotCommandV1) -> str | None:
        """Why the command is rejected, or None. A repeated command gets its first answer."""
        command_id = UUID(command.command_id.root)
        if command_id not in self._answers:
            _remember(self._answers, command_id, self._execute(command))
        return self._answers[command_id]

    def _execute(self, command: RobotCommandV1) -> str | None:
        robot = self._robots.get(command.robot_id.root)
        if robot is None:
            return Reason.unknown_robot
        # A late stop is still executed: stopping is always safe.
        if command.type is not Type.EMERGENCY_STOP and self._is_late(command):
            return Reason.expired
        mission_id = None if command.mission_id is None else UUID(command.mission_id.root)
        session_id = None if command.session_id is None else UUID(command.session_id.root)
        target = command.target
        if session_id is not None:
            if mission_id is None and target is None:
                return self._execute_manual(robot, command.type, session_id)
            return Reason.invalid_command
        no_details = mission_id is None and target is None
        match command.type:
            case Type.START_MISSION if mission_id is not None and target is not None:
                return self._start_mission(robot, mission_id, target.x_m, target.y_m)
            case Type.CANCEL_MISSION if mission_id is not None and target is None:
                return robot.cancel_mission(mission_id)
            case Type.EMERGENCY_STOP if no_details:
                robot.emergency_stop()
                return None
            case Type.RESET_EMERGENCY_STOP if no_details:
                robot.reset_emergency_stop()
                return None
        return Reason.invalid_command

    def _start_mission(self, robot: Robot, mission_id: UUID, x_m: float, y_m: float) -> str | None:
        is_active = robot.mission is not None and robot.mission.mission_id == mission_id
        if mission_id in self._started_missions and not is_active:
            return Reason.invalid_command  # it already ended, or another robot has it
        refusal = robot.start_mission(mission_id, x_m, y_m)
        if refusal is None:
            _remember(self._started_missions, mission_id, None)
        return refusal

    def _execute_manual(self, robot: Robot, type_: Type, session_id: UUID) -> str | None:
        """The two commands that carry a session."""
        match type_:
            case Type.START_MANUAL:
                return self._start_manual(robot, session_id)
            case Type.END_MANUAL:
                return robot.end_manual(session_id)
        return Reason.invalid_command

    def _start_manual(self, robot: Robot, session_id: UUID) -> str | None:
        is_current = robot.driving is not None and robot.driving.session_id == session_id
        if session_id in self._started_sessions and not is_current:
            return Reason.invalid_command  # it already ended, or another robot has it
        refusal = robot.start_manual(session_id)
        if refusal is None:
            _remember(self._started_sessions, session_id, None)
        return refusal

    def _is_late(self, message: RobotCommandV1 | RobotDriveV1) -> bool:
        return self._wall_clock_ms() > unix_ms(datetime.fromisoformat(message.expires_at.root))

    def _say_hello(self, robots: list[Robot]) -> None:
        if not robots:
            return
        self._send("hello", {"robots": [_robot_state(robot) for robot in robots]})
        for robot in robots:
            self._reported_missions[robot.robot_id] = robot.last_mission

    def _report_finished_missions(self) -> None:
        for robot_id, robot in self._robots.items():
            mission = robot.last_mission
            if robot_id in self._in_drop or mission is self._reported_missions.get(robot_id):
                continue
            self._reported_missions[robot_id] = mission
            if mission is not None:
                self._send("mission_finished", {"robot_id": robot_id, **_outcome(mission)})

    def _send(self, event: str, data: dict[str, Any]) -> None:
        """Queue a message. Without a connection it is dropped: the next hello replaces it."""
        if self._outbox is not None:
            self._outbox.put_nowait(json.dumps({"event": event, "data": data}))


async def _send_all(websocket: ClientConnection, outbox: asyncio.Queue[str]) -> None:
    while True:
        await websocket.send(await outbox.get())


def _outcome(mission: Mission) -> dict[str, Any]:
    return {
        "mission_id": str(mission.mission_id),
        "outcome": mission.status,
        "reason": mission.failure_reason,
    }


def _robot_state(robot: Robot) -> dict[str, Any]:
    return {
        "robot_id": robot.robot_id,
        "emergency_stopped": robot.safety.emergency_stopped,
        "active_mission_id": None if robot.mission is None else str(robot.mission.mission_id),
        "last_mission": None if robot.last_mission is None else _outcome(robot.last_mission),
    }


def _remember[Value](memory: dict[UUID, Value], key: UUID, value: Value) -> None:
    """Keep the last REMEMBERED_COMMANDS entries: a dict keeps the order of its insertions."""
    memory[key] = value
    if len(memory) > REMEMBERED_COMMANDS:
        del memory[next(iter(memory))]


def _describe(error: Exception) -> str:
    """The cause of a lost connection, without any text of the backend."""
    if isinstance(error, RegistrationError):
        return str(error)  # already cleaned by registration.py
    if isinstance(error, InvalidStatus):
        return f"refused with HTTP {error.response.status_code}"
    return type(error).__name__

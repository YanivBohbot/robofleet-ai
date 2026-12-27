"""Robot registration with the backend at startup (P1-09, ADR-0011, openapi `registerRobot`).

The simulator logs in once with its ADMIN service account, then registers each scenario robot with
`POST /api/v1/robots`. The backend makes registration idempotent by robot_id: 201 for a new robot,
200 for an identical re-registration, 409 when the attributes differ. A restart therefore creates
no duplicates, as long as the request body stays stable (see SIM_CAPABILITIES).

Retries (bounded exponential backoff, no jitter: one client, no herd to spread):
- login: only on `ConnectError` and `ConnectTimeout`, where no request reached the backend (it may
  still be starting). Login is throttled to 5/min per client IP, a bucket the simulator shares with
  every other login from the same address. A request that may have reached the backend (read or
  write timeout, protocol error) may have used a slot, so it fails at once, like a 429, 401 or 5xx.
- robot POST: transport errors (timeouts included: the POST is idempotent), 5xx and 429, honouring
  a capped `Retry-After`. Never a re-login inside the loop. Other 4xx stop the run at once.

The password and the token never reach logs, error messages or reprs. Response text (problem
details, robot ids) is untrusted: control characters are escaped and each field is capped before
it reaches a terminal line.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from .logs import get_logger
from .scenario import Scenario

LOGIN_PATH = "/api/v1/auth/login"
ROBOTS_PATH = "/api/v1/robots"

# Sent for every simulated AMR: it follows waypoints, carries loads and docks itself to charge.
# The backend compares capabilities on re-registration, so changing this set turns the next start
# into a 409 for every already-registered robot. Sorted, so the body is stable.
SIM_CAPABILITIES: tuple[str, ...] = ("charge_autonomously", "navigate", "transport")

_log = get_logger("registration")

Sleep = Callable[[float], Awaitable[None]]


class RegistrationError(Exception):
    """Registration cannot complete; the simulator must not start publishing."""


class RobotConflictError(RegistrationError):
    """409: the robot exists with different attributes. Fix the scenario or the registry."""


@dataclass(frozen=True)
class ApiCredentials:
    email: str
    password: str = field(repr=False)


@dataclass(frozen=True)
class AccessToken:
    value: str = field(repr=False)
    lifetime_s: float


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 5
    base_delay_s: float = 0.5
    max_delay_s: float = 8.0

    def delay_s(self, attempt: int, retry_after_s: float | None = None) -> float:
        """Delay before attempt `attempt + 1` (attempt counts from 1)."""
        delay = self.base_delay_s * 2 ** (attempt - 1) if retry_after_s is None else retry_after_s
        return min(delay, self.max_delay_s)


@dataclass(frozen=True)
class RobotRegistration:
    """One robot, as openapi `RegisterRobotRequest` (no versions: an omitted version must stay
    omitted, or re-registration would conflict)."""

    robot_id: str
    serial_number: str
    model: str
    site_id: str
    capabilities: tuple[str, ...] = SIM_CAPABILITIES

    def body(self) -> dict[str, Any]:
        return {
            "serial_number": self.serial_number,
            "model": self.model,
            "site_id": self.site_id,
            "capabilities": sorted(self.capabilities),
        }


@dataclass(frozen=True)
class RegisteredRobot:
    robot_id: str
    created: bool


class _LoginResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")
    access_token: str
    token_type: Literal["Bearer"]
    expires_in_s: float
    role: str


class _RobotResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")
    robot_id: str


class _FieldProblem(BaseModel):
    model_config = ConfigDict(extra="ignore")
    field: str | None = None
    message: str | None = None


class _Problem(BaseModel):
    """RFC 9457 problem details; every field optional because the body is untrusted."""

    model_config = ConfigDict(extra="ignore")
    title: str | None = None
    detail: str | None = None
    errors: list[_FieldProblem] = []


def registrations_from_scenario(scenario: Scenario) -> list[RobotRegistration]:
    """The backend derives robot_id = "rbt-" + lowercase serial. A scenario whose robot_id does not
    follow that rule would publish telemetry for a robot the registry knows by another id."""
    robots = []
    for spec in scenario.robots:
        derived = "rbt-" + spec.serial.lower()
        if spec.robot_id != derived:
            raise RegistrationError(
                f"scenario robot {spec.robot_id}: robot_id must be {derived} "
                f"(rbt- + lowercase serial {spec.serial})"
            )
        robots.append(
            RobotRegistration(
                robot_id=spec.robot_id,
                serial_number=spec.serial,
                model=spec.model,
                site_id=scenario.site,
            )
        )
    return robots


_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_FIELD_LIMIT = 200
_MAX_FIELD_ERRORS = 10


def _clean(value: object, limit: int = _FIELD_LIMIT) -> str:
    """Server-supplied text, made safe for one terminal line: control characters (newlines, ANSI
    escapes) become visible `\\xNN` escapes, and the text is capped."""
    text = str(value)
    if len(text) > limit:
        text = text[:limit] + "..."
    return _CONTROL_CHARS.sub(lambda match: f"\\x{ord(match.group()):02x}", text)


def _origin(url: httpx.URL) -> str:
    """scheme://host[:port] only: never the userinfo (user:password@) of a URL."""
    origin = url.copy_with(username=None, password=None, path="/", query=None, fragment=None)
    return str(origin).rstrip("/")


def _describe(response: httpx.Response) -> str:
    """`409 Conflict: detail [field: message]`, from problem details when the body has them."""
    text = f"{response.status_code} {_clean(response.reason_phrase)}".strip()
    try:
        problem = _Problem.model_validate_json(response.content)
    except ValidationError:
        return text
    if problem.detail:
        text += f": {_clean(problem.detail)}"
    fields = [
        f"{_clean(e.field)}: {_clean(e.message)}" if e.message else _clean(e.field)
        for e in problem.errors[:_MAX_FIELD_ERRORS]
    ]
    if fields:
        text += f" [{'; '.join(fields)}]"
    return text


def _retry_after_s(response: httpx.Response) -> float | None:
    """Delay-seconds form only (RFC 9110). str.isdigit() alone accepts "²" or "٣", which float()
    then rejects, so the value must also be ASCII. The HTTP-date form falls back to the backoff."""
    value = response.headers.get("retry-after", "").strip()
    return float(value) if value.isascii() and value.isdigit() else None


async def login(
    client: httpx.AsyncClient,
    credentials: ApiCredentials,
    headers: dict[str, str],
    retry: RetryPolicy,
    sleep: Sleep,
) -> AccessToken:
    """The command channel uses it too."""
    body = {"email": credentials.email, "password": credentials.password}
    for attempt in range(1, retry.max_attempts + 1):
        try:
            response = await client.post(LOGIN_PATH, json=body, headers=headers)
            break
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            # No connection, so no request: the login throttle has not counted this attempt.
            if attempt == retry.max_attempts:
                raise RegistrationError(
                    f"backend unreachable at {_origin(client.base_url)} after {attempt} attempts: "
                    f"{type(error).__name__}"
                ) from error
        except httpx.TransportError as error:
            # The request may have reached the backend and used a slot of the 5/min login bucket.
            raise RegistrationError(
                f"login request to {_origin(client.base_url)} failed after it may have reached "
                f"the backend ({type(error).__name__}); not retried, because login is throttled "
                "to 5 requests per minute per client IP"
            ) from error
        delay = retry.delay_s(attempt)
        _log.warning(
            "backend unreachable, retrying login",
            extra={"fields": {"attempt": attempt, "delay_s": delay}},
        )
        await sleep(delay)
    if response.status_code != httpx.codes.OK:
        hint = " (check SIM_API_EMAIL and SIM_API_PASSWORD)" if response.status_code == 401 else ""
        raise RegistrationError(f"login failed: {_describe(response)}{hint}")
    try:
        accepted = _LoginResponse.model_validate_json(response.content)
    except ValidationError as error:
        raise RegistrationError("login failed: unexpected response body") from error
    _log.info("logged in", extra={"fields": {"email": credentials.email, "role": accepted.role}})
    return AccessToken(accepted.access_token, lifetime_s=accepted.expires_in_s)


async def _register_one(
    client: httpx.AsyncClient,
    robot: RobotRegistration,
    headers: dict[str, str],
    retry: RetryPolicy,
    sleep: Sleep,
) -> RegisteredRobot:
    for attempt in range(1, retry.max_attempts + 1):
        retry_after: float | None = None
        try:
            response = await client.post(ROBOTS_PATH, json=robot.body(), headers=headers)
        except httpx.TransportError as error:
            reason = type(error).__name__
            if attempt == retry.max_attempts:
                raise RegistrationError(
                    f"registering {robot.robot_id}: backend unreachable after {attempt} attempts: "
                    f"{reason}"
                ) from error
        else:
            status = response.status_code
            if status in (httpx.codes.CREATED, httpx.codes.OK):
                return _accepted(robot, response)
            if status == httpx.codes.CONFLICT:
                raise RobotConflictError(
                    f"robot {robot.robot_id} is already registered with different attributes: "
                    f"{_describe(response)}"
                )
            if status != httpx.codes.TOO_MANY_REQUESTS and status < 500:
                raise RegistrationError(f"registering {robot.robot_id}: {_describe(response)}")
            reason = _describe(response)
            if attempt == retry.max_attempts:
                raise RegistrationError(
                    f"registering {robot.robot_id}: {reason} after {attempt} attempts"
                )
            retry_after = _retry_after_s(response)
        delay = retry.delay_s(attempt, retry_after)
        _log.warning(
            "robot registration failed, retrying",
            extra={
                "fields": {
                    "robot_id": robot.robot_id,
                    "attempt": attempt,
                    "reason": reason,
                    "delay_s": delay,
                }
            },
        )
        await sleep(delay)
    raise AssertionError("unreachable: the loop returns or raises")  # pragma: no cover


def _accepted(robot: RobotRegistration, response: httpx.Response) -> RegisteredRobot:
    try:
        returned = _RobotResponse.model_validate_json(response.content).robot_id
    except ValidationError as error:
        raise RegistrationError(
            f"registering {robot.robot_id}: unexpected response body ({response.status_code})"
        ) from error
    if returned != robot.robot_id:
        raise RegistrationError(
            f"registering {robot.robot_id}: the backend answered robot_id {_clean(returned)}; the "
            "simulator would publish under an id the registry does not know"
        )
    created = response.status_code == httpx.codes.CREATED
    _log.info(
        "robot registered" if created else "robot already registered",
        extra={"fields": {"robot_id": robot.robot_id, "created": created}},
    )
    return RegisteredRobot(robot.robot_id, created=created)


async def register_robots(
    client: httpx.AsyncClient,
    credentials: ApiCredentials,
    robots: Sequence[RobotRegistration],
    *,
    correlation_id: str,
    retry: RetryPolicy | None = None,
    sleep: Sleep = asyncio.sleep,
) -> list[RegisteredRobot]:
    """Log in once, then register every robot in order. Raises RegistrationError on failure."""
    policy = retry if retry is not None else RetryPolicy()
    headers = {"X-Correlation-Id": correlation_id}
    token = await login(client, credentials, headers, policy, sleep)
    auth_headers = {**headers, "Authorization": f"Bearer {token.value}"}
    return [await _register_one(client, robot, auth_headers, policy, sleep) for robot in robots]

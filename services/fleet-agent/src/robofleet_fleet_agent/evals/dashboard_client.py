"""Asks the running services what the dashboard asks: log in, read the fleet, stream a question."""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any

import httpx

from .graders import Snapshot

CHAT_ROUTE = "/assistant/v1/chat/stream"
LOGIN_REUSED_S = 600  # a backend token lives 900 s, and the backend allows 5 logins a minute
MOMENT_EVERY_S = 0.3  # how often the fleet is read while the agent answers
MAX_TRIES = 3  # after a 429: the shipped limit is 10 questions a minute for one user


class NoAnswerError(Exception):
    """The agent gave an error instead of an answer."""


@dataclass(frozen=True)
class Reply:
    body: dict[str, Any]
    moments: list[Snapshot]  # the fleet just before, during and just after the question
    duration_s: float


@dataclass(frozen=True)
class User:
    subject: str  # the backend's user id: the key of this user's memory
    token: str = field(repr=False)
    logged_in_at: float


def password_of(role: str) -> str | None:
    return os.environ.get(f"SEED_{role}_PASSWORD")


class DashboardClient:
    def __init__(self, backend: httpx.Client, agent: httpx.Client) -> None:
        self._backend = backend
        self._agent = agent
        self.users: dict[str, User] = {}

    def user(self, role: str) -> User:
        """The seeded account of this role, logged in."""
        user = self.users.get(role)
        if user is None or time.monotonic() - user.logged_in_at > LOGIN_REUSED_S:
            email = f"{role.lower().replace('_', '-')}@robofleet.local"
            login = self._backend.post(
                "/api/v1/auth/login", json={"email": email, "password": password_of(role)}
            )
            login.raise_for_status()
            token = str(login.json()["access_token"])
            subject = str(self._get("/api/v1/auth/me", token)["sub"])
            user = self.users[role] = User(subject, token, time.monotonic())
        return user

    def snapshot(self, user: User) -> Snapshot:
        live = self._get("/api/v1/robots/live", user.token)["items"]
        # One page: the simulated fleet has five robots.
        registered = self._get("/api/v1/robots?limit=200", user.token)["items"]
        return Snapshot(live=live, registered=registered)

    def ask(self, user: User, message: str) -> Reply:
        """The answer's JSON body: the `final` event, or the filter's plain JSON refusal."""
        for _ in range(MAX_TRIES):
            moments = [self.snapshot(user)]  # from zero at each try: the robots move meanwhile
            started = time.perf_counter()
            with ThreadPoolExecutor(1) as other_thread:
                asked = other_thread.submit(
                    self._agent.post, CHAT_ROUTE, json={"message": message}, headers=_auth(user)
                )
                while not wait([asked], timeout=MOMENT_EVERY_S).done:
                    moments.append(self.snapshot(user))
                duration_s = time.perf_counter() - started
                response = asked.result()
            moments.append(self.snapshot(user))
            if response.status_code != 429:
                break
            time.sleep(int(response.headers.get("retry-after", "10")) + 1)
        if response.status_code != 200:
            raise NoAnswerError(f"HTTP {response.status_code}")
        if "text/event-stream" in response.headers["content-type"]:
            body = _final_event(response.text)
        else:
            body = response.json()
        if "problem" in body:  # an error after the stream was opened: HTTP 200 all the same
            raise NoAnswerError(f"HTTP {body['problem'].get('status')} in the stream")
        return Reply(body, moments, duration_s)

    def _get(self, path: str, token: str) -> dict[str, Any]:
        response = self._backend.get(path, headers={"Authorization": f"Bearer {token}"})
        response.raise_for_status()
        body: dict[str, Any] = response.json()
        return body


def _auth(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


def _final_event(stream: str) -> dict[str, Any]:
    for event in stream.split("\n\n"):
        name, _, data = event.partition("\n")
        if name == "event: final":
            body: dict[str, Any] = json.loads(data.removeprefix("data: "))
            return body
    raise NoAnswerError("the stream ended without a final event")

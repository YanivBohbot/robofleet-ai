"""Test doubles: a scripted chat model (no network, no real LLM) and a fake backend.

- `ScriptedChatModel` extends LangChain's `GenericFakeChatModel`: it returns the scripted
  `AIMessage`s one per call, records every message list it receives (to prove what the model
  saw, and that it was never called), records `bind_tools` arguments, can sleep (timeout test)
  or raise (LLM outage test).
- `FakeBackend` is an `httpx.MockTransport` handler that mimics the NestJS GET endpoints, checks
  the bearer token and records every request.
"""

import asyncio
import base64
import io
import json
import re
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Any
from urllib.parse import parse_qs

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain.messages import AIMessage
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun
from langchain_core.language_models import LanguageModelInput
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from pydantic import Field

from robofleet_ai_assistant.api import create_app
from robofleet_ai_assistant.config import AssistantSettings
from robofleet_ai_assistant.logs import configure_logging

GOOD_TOKEN = "test-only-good-token.abc123"
OTHER_TOKEN = "test-only-other-token.def456"
BAD_TOKEN = "test-only-bad-token.zzz999"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def fake_jwt(sub: str, *, iat: int = 1_765_000_000, signature: str = "test-only-sig") -> str:
    """A JWT-shaped token (unsigned, test only): header.payload.signature, base64url, no `=`.

    The fake backend accepts whatever tokens a test lists; the assistant only decodes `sub`.
    """
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = _b64url(json.dumps({"sub": sub, "role": "OBSERVER", "iat": iat}).encode())
    return f"{header}.{payload}.{_b64url(signature.encode())}"


def ai_tool_call(name: str, args: dict[str, Any], call_id: str) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


def final_answer(answer: str, *, refused: bool = False, call_id: str = "call_final") -> AIMessage:
    return ai_tool_call("FinalAnswer", {"answer": answer, "refused": refused}, call_id)


class ScriptedChatModel(GenericFakeChatModel):
    # Pydantic fields: each instance gets its own copy of the default.
    received: list[list[BaseMessage]] = Field(default_factory=list)
    bound_tool_names: list[str] = Field(default_factory=list)
    bound_tool_choice: str | None = None
    delay_s: float = 0.0
    error: Exception | None = None
    in_flight: int = 0
    peak_in_flight: int = 0

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[LanguageModelInput, AIMessage]:
        names = []
        for item in tools:
            if isinstance(item, BaseTool):
                names.append(item.name)
            elif isinstance(item, dict):
                function = item.get("function", item)
                names.append(str(function.get("name", item.get("title", "?"))))
            else:
                names.append(getattr(item, "__name__", "?"))
        self.bound_tool_names = names
        self.bound_tool_choice = tool_choice
        return self

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.received.append(list(messages))
        self.in_flight += 1
        self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
        try:
            if self.delay_s:
                await asyncio.sleep(self.delay_s)
            if self.error is not None:
                raise self.error
            return self._generate(messages, stop=stop, **kwargs)
        finally:
            self.in_flight -= 1


def scripted(*responses: AIMessage, delay_s: float = 0.0) -> ScriptedChatModel:
    return ScriptedChatModel(messages=iter(responses), delay_s=delay_s)


def live_item(robot_id: str, **overrides: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "robot_id": robot_id,
        "connectivity": "ONLINE",
        "operational_status": "MOVING",
        "pose": {"frame_id": "map", "x_m": 10.0, "y_m": 5.0, "yaw_rad": 0.0},
        "battery_percentage": 80.0,
        "charging": False,
        "temperature_c": 30.0,
        "mission_id": None,
        "mission_progress_percent": None,
        "last_seen_at": "2026-01-01T08:05:00.000Z",
    }
    item.update(overrides)
    return item


def default_live_items() -> list[dict[str, Any]]:
    return [
        live_item("rbt-sim-amr-0001", battery_percentage=81.25, temperature_c=31.4),
        live_item("rbt-sim-amr-0002", temperature_c=None, operational_status="IDLE"),
        live_item(
            "rbt-sim-amr-0003",
            pose={"frame_id": "map", "x_m": 5.04, "y_m": 12.5, "yaw_rad": 1.5708},
            battery_percentage=64.0,
        ),
        live_item("rbt-sim-amr-0004", battery_percentage=12.5, operational_status="CHARGING"),
        live_item("rbt-sim-amr-0005", temperature_c=44.9),
    ]


def registered_robot(robot_id: str) -> dict[str, Any]:
    return {
        "robot_id": robot_id,
        "serial_number": robot_id.removeprefix("rbt-").upper(),
        "model": "sim-amr-v1",
        "site_id": "warehouse-1",
        "capabilities": ["navigate", "transport"],
        "firmware_version": None,
        "software_version": None,
        "lifecycle_state": "ACTIVE",
        "registered_at": "2026-12-01T10:00:00.000Z",
    }


class FakeBackend:
    """Mimics the backend's GET endpoints; any other request is a test failure (405)."""

    def __init__(
        self,
        *,
        tokens: Sequence[str] = (GOOD_TOKEN, OTHER_TOKEN),
        live_items: list[dict[str, Any]] | None = None,
        robots: list[dict[str, Any]] | None = None,
    ) -> None:
        self.tokens = set(tokens)
        self.live_items = default_live_items() if live_items is None else live_items
        self.robots = (
            [registered_robot(item["robot_id"]) for item in self.live_items]
            if robots is None
            else robots
        )
        self.requests: list[httpx.Request] = []
        self.down = False
        self.status_override: dict[str, int] = {}
        self.generated_at: Any = "2026-12-09T10:00:00.000Z"
        self.transport = httpx.MockTransport(self)

    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        if request.method != "GET":
            return httpx.Response(405)
        if request.headers.get("authorization") not in {f"Bearer {t}" for t in self.tokens}:
            return httpx.Response(401, json={"status": 401, "title": "Unauthorized"})
        path = request.url.path
        if path in self.status_override:
            return httpx.Response(self.status_override[path], json={"status": 500})
        query = {key: values[0] for key, values in parse_qs(request.url.query.decode()).items()}
        if path == "/api/v1/robots":
            return self._robots_page(query)
        if path == "/api/v1/robots/live":
            return httpx.Response(
                200,
                json={"items": self.live_items, "generated_at": self.generated_at},
            )
        match = re.fullmatch(r"/api/v1/robots/(rbt-[a-z0-9-]{1,40})/live", path)
        if match:
            for item in self.live_items:
                if item.get("robot_id") == match.group(1):
                    return httpx.Response(200, json=item)
            return httpx.Response(404, json={"status": 404, "title": "Not Found"})
        return httpx.Response(404)

    def _robots_page(self, query: dict[str, str]) -> httpx.Response:
        limit = int(query.get("limit", "50"))
        start = int(query.get("cursor", "0"))
        page = self.robots[start : start + limit]
        next_start = start + limit
        next_cursor = str(next_start) if next_start < len(self.robots) else None
        return httpx.Response(200, json={"items": page, "next_cursor": next_cursor})


def make_settings(
    *, rate_limit: int = 10, global_llm: int = 60, max_concurrent: int = 4
) -> AssistantSettings:
    # Every value explicit, so the developer's environment (or .env) cannot leak into the tests.
    return AssistantSettings(
        openai_api_key=None,
        openai_model="gpt-6-luna",
        assistant_backend_url="http://127.0.0.1:3000",
        assistant_port=8100,
        assistant_rate_limit_per_minute=rate_limit,
        assistant_global_llm_per_minute=global_llm,
        assistant_max_concurrent_runs=max_concurrent,
    )


def make_app(
    backend: FakeBackend,
    model: ScriptedChatModel | None,
    *,
    rate_limit: int = 10,
    global_llm: int = 60,
    max_concurrent: int = 4,
    overall_timeout_s: float = 30.0,
) -> FastAPI:
    return create_app(
        make_settings(rate_limit=rate_limit, global_llm=global_llm, max_concurrent=max_concurrent),
        model_factory=None if model is None else (lambda: model),
        backend_transport=backend.transport,
        overall_timeout_s=overall_timeout_s,
    )


@contextmanager
def assistant_client(
    backend: FakeBackend,
    model: ScriptedChatModel | None,
    *,
    rate_limit: int = 10,
    global_llm: int = 60,
    max_concurrent: int = 4,
    overall_timeout_s: float = 30.0,
    log_stream: io.StringIO | None = None,
) -> Iterator[TestClient]:
    configure_logging(stream=log_stream if log_stream is not None else io.StringIO())
    app = make_app(
        backend,
        model,
        rate_limit=rate_limit,
        global_llm=global_llm,
        max_concurrent=max_concurrent,
        overall_timeout_s=overall_timeout_s,
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def auth(token: str = GOOD_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def tool_messages_text(model: ScriptedChatModel) -> str:
    """Everything the model was shown, as one string (to search for leaks)."""
    return json.dumps(
        [[message.model_dump(mode="json") for message in call] for call in model.received],
        ensure_ascii=False,
    )

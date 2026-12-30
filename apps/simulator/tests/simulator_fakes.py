"""Test doubles shared by the simulator tests: a fake Kafka producer and a scripted backend."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import httpx
from confluent_kafka import KafkaError, Message

from robofleet_simulator.kafka_sink import TELEMETRY_TOPIC

# The stub types Message as generic; the runtime class is not subscriptable, hence the string.
DeliveryCallback = Callable[[KafkaError | None, "Message[Any, Any]"], None]

TOKEN = "header.payload.signature"


@dataclass
class FakeProducer:
    """Mimics confluent_kafka.Producer: produce() queues, poll()/flush() serve the callbacks."""

    buffer_errors: int = 0  # the next N produce() calls raise BufferError
    delivery_errors: list[KafkaError] = field(default_factory=list)  # next N deliveries fail
    flush_leaves: int = 0  # messages still queued after flush()
    produced: list[dict[str, Any]] = field(default_factory=list)
    queued: list[tuple[DeliveryCallback, "Message[Any, Any]"]] = field(default_factory=list)
    polls: int = 0
    flush_timeouts: list[float] = field(default_factory=list)
    topics: dict[str, Any] = field(
        default_factory=lambda: {
            TELEMETRY_TOPIC: SimpleNamespace(error=None, partitions={0: None, 1: None, 2: None})
        }
    )

    def produce(
        self,
        topic: str,
        value: str | bytes | None = None,
        key: str | bytes | None = None,
        *,
        on_delivery: DeliveryCallback | None = None,
        headers: list[tuple[str, str | bytes | None]] | None = None,
    ) -> None:
        if self.buffer_errors:
            self.buffer_errors -= 1
            raise BufferError("Local: Queue full")
        self.produced.append({"topic": topic, "value": value, "key": key, "headers": headers})
        assert on_delivery is not None
        key_bytes = key.encode() if isinstance(key, str) else key
        value_bytes = value.encode() if isinstance(value, str) else value
        self.queued.append(
            (on_delivery, Message(topic=topic, partition=0, key=key_bytes, value=value_bytes))
        )

    def _serve(self) -> int:
        served = 0
        while self.queued:
            callback, message = self.queued.pop(0)
            error = self.delivery_errors.pop(0) if self.delivery_errors else None
            callback(error, message)
            served += 1
        return served

    def poll(self, timeout: float = -1) -> int:
        self.polls += 1
        return self._serve()

    def flush(self, timeout: float = -1) -> int:
        self.flush_timeouts.append(timeout)
        self._serve()
        return self.flush_leaves

    def list_topics(self, topic: str | None = None, timeout: float = -1) -> Any:
        return SimpleNamespace(topics=self.topics)

    def __len__(self) -> int:
        return len(self.queued)


Reply = httpx.Response | Exception | Callable[[httpx.Request], httpx.Response]


def robot_body(request: httpx.Request) -> dict[str, Any]:
    """The `Robot` the real backend would return for a registration request."""
    sent = json.loads(request.content)
    return {
        "robot_id": "rbt-" + sent["serial_number"].lower(),
        "serial_number": sent["serial_number"],
        "model": sent["model"],
        "site_id": sent["site_id"],
        "capabilities": sent["capabilities"],
        "firmware_version": None,
        "software_version": None,
        "lifecycle_state": "ACTIVE",
        "registered_at": "2026-12-08T10:00:00.000Z",
    }


@dataclass
class FakeBackend:
    """Scripted backend for httpx.MockTransport. Replies are consumed in order; once a list is
    empty, login succeeds and robots get 201."""

    login_replies: list[Reply] = field(default_factory=list)
    robot_replies: list[Reply] = field(default_factory=list)
    requests: list[httpx.Request] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply: Reply
        if request.url.path == "/api/v1/auth/login":
            reply = self.login_replies.pop(0) if self.login_replies else self._token()
        elif request.url.path == "/api/v1/robots":
            if self.robot_replies:
                reply = self.robot_replies.pop(0)
            else:
                reply = httpx.Response(201, json=robot_body(request))
        else:
            reply = httpx.Response(404)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx.Response):
            return reply
        return reply(request)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    @staticmethod
    def _token() -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "access_token": TOKEN,
                "token_type": "Bearer",
                "expires_in_s": 900,
                "role": "SIMULATOR",
            },
        )

    def calls(self, path: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path == path]

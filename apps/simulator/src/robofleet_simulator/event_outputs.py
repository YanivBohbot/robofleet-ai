"""TelemetrySink port (ADR-0009) and the adapters that do not need infrastructure.

The engine only knows this port. P1-09 adds a KafkaSink; tests use InMemorySink. A sink gets the
Kafka message key (robot_id, the ordering unit) and the canonical JSON bytes.
"""

import hashlib
from dataclasses import dataclass, field
from typing import IO, Protocol


class TelemetrySink(Protocol):
    async def send(self, key: str, value: bytes) -> None: ...

    async def close(self) -> None: ...


@dataclass
class InMemorySink:
    """Keeps every message in order. The determinism tests hash its content."""

    messages: list[tuple[str, bytes]] = field(default_factory=list)
    closed: bool = False

    async def send(self, key: str, value: bytes) -> None:
        self.messages.append((key, value))

    async def close(self) -> None:
        self.closed = True

    def digest(self) -> str:
        """SHA-256 over every (key, value), length-prefixed so boundaries cannot be confused."""
        sha = hashlib.sha256()
        for key, value in self.messages:
            for part in (key.encode("utf-8"), value):
                sha.update(len(part).to_bytes(8, "big"))
                sha.update(part)
        return sha.hexdigest()


@dataclass
class JsonLinesSink:
    """Writes one JSON document per line (CLI output, debugging). The key is not written: the
    payload already carries robot_id."""

    stream: IO[str]

    async def send(self, key: str, value: bytes) -> None:
        self.stream.write(value.decode("utf-8") + "\n")

    async def close(self) -> None:
        self.stream.flush()

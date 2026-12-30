"""Heartbeat-file health signal (no HTTP in this worker).

While the consume loop is healthy it rewrites the file at most every `health_interval_s` with the
current UTC time. A container healthcheck checks the file's age. The loop stops beating while it
waits out a Redis outage, and the file is removed at shutdown. File I/O runs in a worker thread,
never on the event loop.
"""

import asyncio
from datetime import UTC, datetime
from pathlib import Path


class HealthFile:
    def __init__(self, path: Path) -> None:
        self.path = path

    async def beat(self) -> None:
        stamp = datetime.now(UTC).isoformat(timespec="milliseconds")
        await asyncio.to_thread(self.path.write_text, stamp + "\n", encoding="utf-8")

    async def clear(self) -> None:
        await asyncio.to_thread(self.path.unlink, missing_ok=True)

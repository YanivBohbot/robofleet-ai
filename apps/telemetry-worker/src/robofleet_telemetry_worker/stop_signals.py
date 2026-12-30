"""Stop signals -> an asyncio.Event the consume loop checks between records.

- Linux/macOS: `loop.add_signal_handler` for SIGTERM (docker stop, Kubernetes) and SIGINT.
- Windows: asyncio has no `add_signal_handler`, so `signal.signal` handles SIGINT (Ctrl+C),
  SIGBREAK (Ctrl+Break, or CTRL_BREAK_EVENT sent to the process group) and SIGTERM. The handler
  runs on the main thread and hands the stop over with `call_soon_threadsafe`.

Either way the worker then finishes the current record, commits, and closes the consumer and Redis.
The two variants are separate module-level definitions so mypy checks the one of its platform
without flagging the other as unreachable.
"""

import asyncio
import signal
import sys
from collections.abc import Callable
from types import FrameType

if sys.platform == "win32":

    def install_stop_handlers(
        loop: asyncio.AbstractEventLoop, stop: asyncio.Event
    ) -> Callable[[], None]:
        """Install the handlers; returns a function that restores the previous ones."""

        def handler(_signum: int, _frame: FrameType | None) -> None:
            loop.call_soon_threadsafe(stop.set)

        signals = (signal.SIGINT, signal.SIGBREAK, signal.SIGTERM)
        previous = {sig: signal.signal(sig, handler) for sig in signals}

        def restore() -> None:
            for sig, old in previous.items():
                signal.signal(sig, old)

        return restore

else:

    def install_stop_handlers(
        loop: asyncio.AbstractEventLoop, stop: asyncio.Event
    ) -> Callable[[], None]:
        """Install the handlers; returns a function that removes them."""
        signals = (signal.SIGTERM, signal.SIGINT)
        for sig in signals:
            loop.add_signal_handler(sig, stop.set)

        def remove() -> None:
            for sig in signals:
                loop.remove_signal_handler(sig)

        return remove

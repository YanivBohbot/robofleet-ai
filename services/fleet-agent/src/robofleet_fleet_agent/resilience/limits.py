"""Per-request limits: model turns, tokens, structured-answer attempts, and the deadline.

Role in the architecture: the cost and runaway guard of one question, applied by
`agents/fleet_assistant.py`. The API adds the outer 30 s timeout and the rate limits.

Strands concepts shown here (verified in strands 1.69.0):
- `Limits` (`strands/types/agent.py`), passed to `agent.invoke_async(..., limits=...)`. When a
  limit is reached the loop stops at the next turn boundary with `stop_reason="limit_turns"`,
  `"limit_total_tokens"`... and no exception. Token limits are soft (checked between turns).
  `structured_output_attempts` also turns a failed forced answer into a stop reason instead of a
  `StructuredOutputException`.
- `cancel_signal` (a `threading.Event`, `Agent.invoke_async`): the agent checks it while the
  model streams and between tools, then returns `stop_reason="cancelled"`. Bedrock calls run in
  a worker thread (`asyncio.to_thread`), which asyncio cancellation alone cannot stop; the
  signal can. `Deadline` sets it when the time is up.
"""

import asyncio
import threading
from types import TracebackType

from strands.types.agent import Limits

MAX_TURNS = 8  # one turn = one model call + the tools it asked for
# Input + output, summed over the request's model calls. Strands checks Bedrock's `totalTokens`,
# which INCLUDES the prompt-cache reads and writes (`strands/agent/invocation_context.py`), so the
# cache lowers the price of a call but not its weight here. Each call re-sends the system prompt
# and every tool spec; 90k leaves room for 3 to 4 tool rounds (ADR-0019, 2026-12-16).
MAX_TOTAL_TOKENS = 90_000
MAX_STRUCTURED_OUTPUT_ATTEMPTS = 2
MAX_OUTPUT_TOKENS_PER_CALL = 800  # set on the model (models/bedrock.py)
MAX_ANSWER_CHARS = 4000  # the answer returned to the dashboard is cut here


def request_limits() -> Limits:
    return Limits(
        turns=MAX_TURNS,
        total_tokens=MAX_TOTAL_TOKENS,
        structured_output_attempts=MAX_STRUCTURED_OUTPUT_ATTEMPTS,
    )


class Deadline:
    """A `threading.Event` that is set after `seconds` (on the running loop's timer).

    with Deadline(25.0) as deadline:
        await agent.invoke_async(..., cancel_signal=deadline.signal)
    if deadline.expired: ...
    """

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self.signal = threading.Event()
        self._timer: asyncio.TimerHandle | None = None

    def __enter__(self) -> "Deadline":
        self._timer = asyncio.get_running_loop().call_later(self.seconds, self.signal.set)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._timer is not None:
            self._timer.cancel()

    @property
    def expired(self) -> bool:
        return self.signal.is_set()

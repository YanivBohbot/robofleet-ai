"""The limits of a run and the deadline signal."""

import asyncio
import threading

from robofleet_fleet_agent.agent.limits import (
    MAX_STRUCTURED_OUTPUT_ATTEMPTS,
    MAX_TOTAL_TOKENS,
    MAX_TURNS,
    Deadline,
    request_limits,
)


def test_request_limits() -> None:
    assert request_limits() == {
        "turns": MAX_TURNS,
        "total_tokens": MAX_TOTAL_TOKENS,
        "structured_output_attempts": MAX_STRUCTURED_OUTPUT_ATTEMPTS,
    }


def test_the_deadline_fires_after_its_delay() -> None:
    async def scenario() -> tuple[bool, bool]:
        with Deadline(0.05) as deadline:
            before = deadline.expired
            await asyncio.sleep(0.15)
            return before, deadline.expired

    assert asyncio.run(scenario()) == (False, True)


def test_leaving_the_block_cancels_the_timer() -> None:
    async def scenario() -> bool:
        with Deadline(0.05) as deadline:
            pass
        await asyncio.sleep(0.15)
        return deadline.expired

    assert asyncio.run(scenario()) is False


def test_another_party_setting_the_signal_is_not_an_expiry() -> None:
    async def scenario() -> tuple[bool, bool]:
        shared = threading.Event()
        with Deadline(10.0, shared) as deadline:
            shared.set()  # a client disconnect, on the streaming route
            return deadline.signal.is_set(), deadline.expired

    assert asyncio.run(scenario()) == (True, False)


def test_a_timer_after_a_disconnect_is_not_an_expiry() -> None:
    async def scenario() -> bool:
        shared = threading.Event()
        with Deadline(0.05, shared) as deadline:
            shared.set()  # the client left first
            await asyncio.sleep(0.15)  # then the timer fires
            return deadline.expired

    assert asyncio.run(scenario()) is False


def test_a_timer_first_is_an_expiry_even_if_the_run_then_ends() -> None:
    async def scenario() -> bool:
        shared = threading.Event()
        with Deadline(0.05, shared) as deadline:
            await asyncio.sleep(0.15)  # the timer fires, the run ends on its own afterwards
        shared.set()  # a late disconnect changes nothing
        return deadline.expired

    assert asyncio.run(scenario()) is True

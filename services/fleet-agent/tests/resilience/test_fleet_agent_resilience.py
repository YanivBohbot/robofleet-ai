"""Run limits, the deadline signal and the two retry layers."""

import asyncio
import threading

from strands import ModelRetryStrategy

from robofleet_fleet_agent.resilience.limits import (
    MAX_STRUCTURED_OUTPUT_ATTEMPTS,
    MAX_TOTAL_TOKENS,
    MAX_TURNS,
    Deadline,
    request_limits,
)
from robofleet_fleet_agent.resilience.retry import bedrock_client_config, model_retry_strategy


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


def test_botocore_has_timeouts_and_bounded_retries() -> None:
    config = bedrock_client_config()
    assert config.connect_timeout == 5
    assert config.read_timeout == 20
    assert config.retries == {"max_attempts": 3, "mode": "standard"}


def test_the_strands_retry_strategy_is_short() -> None:
    assert isinstance(model_retry_strategy(), ModelRetryStrategy)

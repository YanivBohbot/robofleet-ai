"""`McpServer`: one restart for everyone, a pause between two, and a clean stop.

The real lifecycle class around `FakeMcpClient`, driven directly. The same class around real
processes: `test_fleet_agent_mcp_stdio_process.py`.
"""

import asyncio
import io
import json
import threading
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fleet_agent_fakes import DEAD_TEXT, FakeMcpClient, mcp_server

from robofleet_fleet_agent.agent.tools.data_sources import Recovery
from robofleet_fleet_agent.agent.tools.incident_notes import mcp_server as server_module
from robofleet_fleet_agent.agent.tools.incident_notes.mcp_server import RESTART_DELAY_S, McpServer
from robofleet_fleet_agent.config.json_logs import configure_logging

NOT_CANCELLED = threading.Event()


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def run_started(
    client: FakeMcpClient,
    scenario: Callable[[McpServer], Awaitable[None]],
    clock: Clock | None = None,
) -> McpServer:
    """Start the server, run the scenario, and return the server for the assertions."""
    server = mcp_server(client, clock=clock or Clock())

    async def run() -> None:
        assert len(await server.start()) == 2
        await scenario(server)

    asyncio.run(run())
    return server


async def in_thread(event: threading.Event) -> None:
    assert await asyncio.to_thread(event.wait, 10)


def hold_next_start(client: FakeMcpClient) -> None:
    client.starting.clear()
    client.may_start.clear()


def test_a_live_server_is_left_alone() -> None:
    client = FakeMcpClient()

    async def scenario(server: McpServer) -> None:
        assert await server.recover(0, NOT_CANCELLED) is Recovery.HEALTHY

    server = run_started(client, scenario)
    assert client.starts == 1
    assert not client.stopped
    assert server.restarts == 0


def test_failures_together_cause_one_check_and_one_restart() -> None:
    client = FakeMcpClient()

    async def scenario(server: McpServer) -> None:
        client.die()
        found = await asyncio.gather(*(server.recover(0, NOT_CANCELLED) for _ in range(5)))
        assert found == [Recovery.RESTARTED] * 5

    server = run_started(client, scenario)
    assert client.starts == 2  # the boot, one restart
    assert client.health_checks == 2  # the boot's listing, one check
    assert server.restarts == 1


def test_a_failure_older_than_the_restart_only_calls_again() -> None:
    # The call failed on the old process, but it asks after someone else's restart is over.
    client = FakeMcpClient()

    async def scenario(server: McpServer) -> None:
        client.die()
        await server.recover(0, NOT_CANCELLED)
        checks = client.health_checks
        assert await server.recover(0, NOT_CANCELLED) is Recovery.RESTARTED
        assert client.health_checks == checks

    run_started(client, scenario)
    assert client.starts == 2


def test_a_server_that_keeps_dying_is_restarted_once_per_delay() -> None:
    client, clock = FakeMcpClient(), Clock()

    async def scenario(server: McpServer) -> None:
        client.dies_at_once = True
        client.die()
        assert await server.recover(0, NOT_CANCELLED) is Recovery.RESTARTED
        clock.now += RESTART_DELAY_S - 1
        for _ in range(3):
            assert await server.recover(1, NOT_CANCELLED) is Recovery.DOWN
        assert client.starts == 2
        clock.now += 1
        assert await server.recover(1, NOT_CANCELLED) is Recovery.RESTARTED
        assert client.starts == 3

    run_started(client, scenario, clock)


def test_a_failed_restart_may_be_tried_again_after_the_delay() -> None:
    client, clock = FakeMcpClient(), Clock()

    async def scenario(server: McpServer) -> None:
        client.die()
        client.fail_start = True
        assert await server.recover(0, NOT_CANCELLED) is Recovery.DOWN
        assert client.stopped
        client.fail_start = False
        assert await server.recover(0, NOT_CANCELLED) is Recovery.DOWN  # too early
        assert client.starts == 2
        clock.now += RESTART_DELAY_S
        assert await server.recover(0, NOT_CANCELLED) is Recovery.RESTARTED

    server = run_started(client, scenario, clock)
    assert server.restarts == 1


def test_a_cancelled_request_leaves_at_once_and_the_restart_goes_on_for_the_others() -> None:
    client = FakeMcpClient()

    async def scenario(server: McpServer) -> None:
        client.die()
        hold_next_start(client)
        signal = threading.Event()
        by_signal = asyncio.create_task(server.recover(0, signal))  # this one begins the restart
        by_task = asyncio.create_task(server.recover(0, NOT_CANCELLED))
        waiting = asyncio.create_task(server.recover(0, NOT_CANCELLED))
        await in_thread(client.starting)

        signal.set()  # a deadline or a disconnect
        by_task.cancel()  # the API's hard timeout
        assert await asyncio.wait_for(by_signal, 2) is Recovery.DOWN
        with pytest.raises(asyncio.CancelledError):
            await by_task
        assert not waiting.done()  # not released early

        client.may_start.set()
        assert await asyncio.wait_for(waiting, 5) is Recovery.RESTARTED

    server = run_started(client, scenario)
    assert client.starts == 2
    assert server.restarts == 1


def test_a_request_waits_a_limited_time_and_the_restart_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeMcpClient()

    async def scenario(server: McpServer) -> None:
        client.die()
        hold_next_start(client)
        monkeypatch.setattr(server_module, "RECOVERY_WAIT_S", 0.1)
        assert await asyncio.wait_for(server.recover(0, NOT_CANCELLED), 5) is Recovery.DOWN
        # The limit is for the recovery, not for each call: a second one does not wait again.
        monkeypatch.setattr(server_module, "RECOVERY_WAIT_S", 60.0)
        assert await asyncio.wait_for(server.recover(0, NOT_CANCELLED), 5) is Recovery.DOWN
        client.may_start.set()
        assert server._recovery is not None
        assert await asyncio.wait_for(server._recovery, 5) is Recovery.RESTARTED

    server = run_started(client, scenario)
    assert client.starts == 2
    assert server.restarts == 1


def test_a_full_default_thread_pool_does_not_kill_a_healthy_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeMcpClient()

    async def scenario(server: McpServer) -> None:
        monkeypatch.setattr(server_module, "ANSWER_TIMEOUT_S", 1.0)
        # One worker, kept busy: what many Bedrock calls at once do to the default pool.
        busy = threading.Event()
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
        blocked = asyncio.create_task(asyncio.to_thread(busy.wait, 10))
        await asyncio.sleep(0)
        try:
            assert await server.recover(0, NOT_CANCELLED) is Recovery.HEALTHY
        finally:
            busy.set()
            await blocked

    run_started(client, scenario)
    assert not client.aborted


def test_a_start_that_hangs_is_aborted(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeMcpClient()

    async def scenario(server: McpServer) -> None:
        monkeypatch.setattr(server_module, "START_TIMEOUT_S", 0.1)
        client.die()
        hold_next_start(client)
        assert await asyncio.wait_for(server.recover(0, NOT_CANCELLED), 5) is Recovery.DOWN

    run_started(client, scenario)
    assert client.aborted
    assert client.stopped


def test_a_server_that_does_not_answer_the_check_counts_as_dead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeMcpClient()
    freed = threading.Event()
    aborts: list[bool] = []

    stop = client.stop

    def stop_frees(*exc_info: Any) -> None:  # so the stop must not queue behind the listing
        freed.set()
        stop(*exc_info)

    async def scenario(server: McpServer) -> None:
        listing = client.list_tools_sync

        def hangs() -> Any:
            assert freed.wait(10)
            return listing()

        monkeypatch.setattr(server_module, "ANSWER_TIMEOUT_S", 0.1)
        monkeypatch.setattr(client, "list_tools_sync", hangs)
        monkeypatch.setattr(client, "stop", stop_frees)
        monkeypatch.setattr(server, "_abort", lambda: aborts.append(True))
        assert await asyncio.wait_for(server.recover(0, NOT_CANCELLED), 5) is Recovery.RESTARTED

    run_started(client, scenario)
    assert aborts == [True]
    assert client.starts == 2


def test_a_cancelled_boot_aborts_the_start_and_can_still_be_stopped() -> None:
    client = FakeMcpClient()
    server = mcp_server(client)

    async def scenario() -> None:
        hold_next_start(client)
        booting = asyncio.create_task(server.start())
        await in_thread(client.starting)
        booting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await booting
        await asyncio.wait_for(server.stop(), 5)

    asyncio.run(scenario())
    assert client.aborted
    assert client.stopped


def test_nothing_restarts_after_stop() -> None:
    client = FakeMcpClient()

    async def scenario(server: McpServer) -> None:
        client.die()
        await server.stop()
        assert await server.recover(0, NOT_CANCELLED) is Recovery.DOWN

    run_started(client, scenario)
    assert client.starts == 1
    assert client.stopped


def test_stop_repeats_an_abort_that_came_before_the_transport_was_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeMcpClient()
    aborts: list[bool] = []

    def abort() -> None:
        aborts.append(True)
        if len(aborts) == 2:  # the first one found nothing to close
            client.abort()

    async def scenario(server: McpServer) -> None:
        monkeypatch.setattr(server, "_abort", abort)
        client.die()
        hold_next_start(client)
        waiting = asyncio.create_task(server.recover(0, NOT_CANCELLED))
        await in_thread(client.starting)
        await asyncio.wait_for(server.stop(), 5)
        assert await waiting is Recovery.DOWN

    run_started(client, scenario)
    assert client.stopped


def test_stop_ends_a_restart_in_progress() -> None:
    client = FakeMcpClient()

    async def scenario(server: McpServer) -> None:
        client.die()
        hold_next_start(client)
        waiting = asyncio.create_task(server.recover(0, NOT_CANCELLED))
        await in_thread(client.starting)
        await asyncio.wait_for(server.stop(), 5)  # far less than START_TIMEOUT_S
        assert await asyncio.wait_for(waiting, 1) is Recovery.DOWN

    server = run_started(client, scenario)
    assert client.aborted
    assert client.stopped
    assert server.restarts == 0


@pytest.mark.parametrize("fails", [False, True], ids=["ok", "failed"])
def test_a_restart_writes_one_line_without_the_raw_text(fails: bool) -> None:
    client = FakeMcpClient()
    stream = io.StringIO()
    configure_logging(stream=stream)

    async def scenario(server: McpServer) -> None:
        client.die()
        client.fail_start = fails
        await asyncio.gather(*(server.recover(0, NOT_CANCELLED) for _ in range(3)))

    run_started(client, scenario)
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    [line] = [line for line in lines if line["msg"] == "mcp server restart"]
    assert line["outcome"] == ("failed" if fails else "ok")
    assert line["error_class"] == ("MCPClientInitializationError" if fails else None)
    assert line["duration_ms"] >= 0
    assert DEAD_TEXT not in stream.getvalue()

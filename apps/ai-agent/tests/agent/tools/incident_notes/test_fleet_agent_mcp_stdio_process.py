"""`McpServer` and `StdioTransport` around REAL child processes (no Docker, no Node.js).

    uv run pytest -m integration -k mcp_stdio_process

The server is a few lines of Python using the MCP SDK's own `MCPServer`, run with this
interpreter. Its one tool returns its process id: the tests kill exactly that process, as a crash
would, and check that no process is left behind.
"""

import asyncio
import os
import platform
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fleet_agent_fakes import ScriptedModel, final_answer, run_agent, tool_call
from mcp import StdioServerParameters
from strands.tools.mcp import MCPClient

from robofleet_fleet_agent.agent.middleware.failed_tool_calls import INVALID_ARGUMENTS
from robofleet_fleet_agent.agent.tools.data_sources import Recovery
from robofleet_fleet_agent.agent.tools.incident_notes import mcp_server as server_module
from robofleet_fleet_agent.agent.tools.incident_notes.mcp_server import McpServer
from robofleet_fleet_agent.agent.tools.incident_notes.stdio_transport import StdioTransport

pytestmark = pytest.mark.integration  # several process starts: about 15 s in all

NOT_CANCELLED = threading.Event()
KILL = getattr(signal, "SIGKILL", signal.SIGTERM)  # Windows has no SIGKILL: SIGTERM kills there
# Each start appends its pid to the file given as argument, so a test knows every process.
PID_SERVER = """
import os, sys

with open(sys.argv[1], "a") as pids:
    print(os.getpid(), file=pids)
from mcp.server import MCPServer  # slow: the session is not ready until long after the pid is

server = MCPServer("pid-server")

@server.tool()
def pid(note: str = "") -> int:
    return os.getpid()

server.run()
"""
# Starts, reads its input, never answers: what `startup_timeout` alone does not survive.
SILENT_SERVER = """
import os, sys

with open(sys.argv[1], "a") as pids:
    print(os.getpid(), file=pids)
for _ in sys.stdin:
    pass
"""


def real_server(code: str, pid_file: Path) -> McpServer:
    transport = StdioTransport(
        StdioServerParameters(command=sys.executable, args=["-c", code, str(pid_file)])
    )
    return McpServer(MCPClient(transport.connect, prefix="mongo"), transport.abort)


def pids(pid_file: Path) -> list[int]:
    return [int(line) for line in pid_file.read_text().split()]


def is_running(pid: int) -> bool:
    if platform.system() == "Windows":  # there, `os.kill(pid, 0)` would send a Ctrl+C event
        listed = subprocess.run(  # noqa: S603 - a fixed command and an integer
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
        )
        return f'"{pid}"' in listed.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def kill(pid: int) -> None:
    os.kill(pid, KILL)
    limit = time.monotonic() + 10
    while is_running(pid):
        assert time.monotonic() < limit, "the killed server is still running"
        time.sleep(0.02)


def test_an_agent_gets_its_answer_from_a_new_process_after_a_kill(tmp_path: Path) -> None:
    pid_file = tmp_path / "pids"
    server = real_server(PID_SERVER, pid_file)
    tools = asyncio.run(server.start())
    try:
        assert [tool.tool_name for tool in tools] == ["mongo_pid"]
        [first] = pids(pid_file)
        kill(first)
        model = ScriptedModel(
            [tool_call("mongo_pid"), tool_call("mongo_pid")], [final_answer("Restarted.")]
        )
        answer, _ = run_agent(model, mcp_tools=tools, mcp_server=server)
    finally:
        asyncio.run(server.stop())

    assert answer.tools_used == ["mongo_pid"]
    [_, second] = pids(pid_file)  # two failed calls, one new process
    assert all(f'"result":{second}' in result for result in model.tool_results())
    assert "Connection closed" not in model.seen()
    assert not is_running(second)


@pytest.mark.parametrize("arguments", [{"note": "\ud800"}, {"filter": [{"\ud800": 1}]}])
def test_an_argument_that_cannot_be_encoded_never_reaches_the_server(
    tmp_path: Path, arguments: dict[str, object]
) -> None:
    # Sent, it makes the MCP SDK close the session of every user.
    pid_file = tmp_path / "pids"
    server = real_server(PID_SERVER, pid_file)
    tools = asyncio.run(server.start())
    try:
        model = ScriptedModel(
            [tool_call("mongo_pid", arguments)], [tool_call("mongo_pid")], [final_answer("ok")]
        )
        run_agent(model, mcp_tools=tools, mcp_server=server)
    finally:
        asyncio.run(server.stop())
    refused, answered = model.tool_results()
    assert INVALID_ARGUMENTS in refused
    [only] = pids(pid_file)
    assert f'"result":{only}' in answered
    assert server.restarts == 0


def test_a_silent_server_does_not_block_the_start_and_leaves_no_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server_module, "START_TIMEOUT_S", 2.0)
    pid_file = tmp_path / "pids"
    server = real_server(SILENT_SERVER, pid_file)

    async def scenario() -> None:
        assert await asyncio.wait_for(server.start(), 15) == ()
        await asyncio.wait_for(server.stop(), 5)

    asyncio.run(scenario())
    [pid] = pids(pid_file)
    assert not is_running(pid)


def test_a_stop_during_a_restart_leaves_no_process(tmp_path: Path) -> None:
    pid_file = tmp_path / "pids"
    server = real_server(PID_SERVER, pid_file)

    async def scenario() -> None:
        await server.start()
        [first] = pids(pid_file)
        await asyncio.to_thread(kill, first)
        waiting = asyncio.create_task(server.recover(0, NOT_CANCELLED))
        limit = time.monotonic() + 10
        while len(pids(pid_file)) < 2:  # the new process exists, its session is not ready
            assert time.monotonic() < limit
            await asyncio.sleep(0.01)
        await asyncio.wait_for(server.stop(), 10)
        assert await waiting is Recovery.DOWN
        assert server.restarts == 0  # the restart really was in progress

    asyncio.run(scenario())
    [_, second] = pids(pid_file)
    assert not is_running(second)

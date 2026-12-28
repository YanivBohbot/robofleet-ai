"""`--sink kafka`: register the scenario robots with the backend, then run on a KafkaSink, with the
command channel open to the backend (ADR-0026).

Order matters: the producer is created only after every robot is registered, so no event is ever
published for a robot the registry does not know. Before the run, the topic is checked, so a
missing topic or an unreachable broker stops the simulator at once instead of after the run.

Boot epoch (ADR-0018): every event carries payload.boot_epoch, the Unix time in milliseconds at
which this run started (read once, here at the edge, never inside the simulation). A restarted
simulator starts its sequences at 0 again; its later boot epoch makes the worker take its events at
once and refuse the records of the earlier run.
"""

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx
from confluent_kafka import Producer

from . import __version__
from .command_channel import CommandChannel, OpenConnection, channel_url, open_connection
from .config import KafkaModeConfig
from .engine import RunStats, Simulation, run_correlation_id
from .events import MAX_BOOT_EPOCH
from .kafka_sink import KafkaSink, ProducerPort, producer_config
from .logs import correlation_id_var, get_logger
from .registration import (
    AccessToken,
    RegisteredRobot,
    RetryPolicy,
    Sleep,
    login,
    register_robots,
    registrations_from_scenario,
)
from .scenario import Scenario

HTTP_TIMEOUT_S = 10.0

ProducerFactory = Callable[[str, str], ProducerPort]
WallClockMs = Callable[[], int]

_log = get_logger("kafka_mode")


@dataclass(frozen=True)
class KafkaRunReport:
    stats: RunStats
    registered: list[RegisteredRobot]
    delivered: int


def _wall_clock_ms() -> int:
    return time.time_ns() // 1_000_000


def _real_producer(bootstrap_servers: str, client_id: str) -> ProducerPort:
    return Producer(producer_config(bootstrap_servers, client_id))


def _api_client(
    config: KafkaModeConfig, transport: httpx.AsyncBaseTransport | None
) -> httpx.AsyncClient:
    # trust_env=False: no proxy or netrc from the environment between the simulator and its
    # backend, so the service-account credentials only go where SIM_API_BASE_URL says.
    return httpx.AsyncClient(
        base_url=config.api_base_url,
        timeout=HTTP_TIMEOUT_S,
        transport=transport,
        trust_env=False,
    )


async def _run_with_channel(
    simulation: Simulation, channel: CommandChannel, duration_s: float
) -> RunStats:
    """The channel is a separate task, so losing the backend never stops the simulation."""
    simulation.before_step = channel.before_step
    simulation.after_step = channel.after_step
    channel_task = asyncio.create_task(channel.run(), name="command-channel")
    try:
        return await simulation.run(duration_s)
    finally:
        channel_task.cancel()
        await asyncio.wait([channel_task])


async def run_kafka_mode(
    scenario: Scenario,
    config: KafkaModeConfig,
    *,
    duration_s: float,
    real_time_factor: float | None,
    instance_id: str,
    transport: httpx.AsyncBaseTransport | None = None,
    producer_factory: ProducerFactory = _real_producer,
    retry: RetryPolicy | None = None,
    sleep: Sleep = asyncio.sleep,
    open_channel: OpenConnection = open_connection,
    boot_epoch: int | None = None,
    wall_clock_ms: WallClockMs = _wall_clock_ms,
) -> KafkaRunReport:
    """Raises RegistrationError or KafkaSinkError; the CLI turns them into one stderr line.

    `boot_epoch` None (the default) means: the wall-clock time of this call, in Unix ms."""
    epoch = wall_clock_ms() if boot_epoch is None else boot_epoch
    if not 0 <= epoch <= MAX_BOOT_EPOCH:  # before any I/O, not after the registration
        raise ValueError("boot_epoch must be an integer from 0 to 2^53 - 1")
    correlation_id = run_correlation_id(scenario)
    correlation_id_var.set(correlation_id)
    robots = registrations_from_scenario(scenario)

    async with _api_client(config, transport) as client:
        registered = await register_robots(
            client,
            config.credentials,
            robots,
            correlation_id=correlation_id,
            retry=retry,
            sleep=sleep,
        )

    sink = KafkaSink(producer_factory(config.bootstrap_servers, f"python-simulator-{instance_id}"))
    try:
        await sink.ensure_topic()
    except BaseException:
        await sink.close()  # nothing was produced; releases the poll task and the producer queue
        raise
    simulation = Simulation(
        scenario,
        sink,
        producer_instance=instance_id,
        producer_version=__version__,
        real_time_factor=real_time_factor,
        boot_epoch=epoch,
    )
    _log.info(
        "simulation started",
        extra={
            "fields": {"robots": len(registered), "duration_s": duration_s, "boot_epoch": epoch}
        },
    )
    # Opened once: building an HTTP client is slow, and the simulation shares this event loop.
    async with _api_client(config, transport) as client:

        async def channel_login() -> AccessToken:
            once = RetryPolicy(max_attempts=1)  # the channel has its own wait between attempts
            headers = {"X-Correlation-Id": correlation_id}
            return await login(client, config.credentials, headers, once, sleep)

        channel = CommandChannel(
            simulation.robots,
            url=channel_url(config.api_base_url),
            login=channel_login,
            is_online=simulation.is_online,
            wall_clock_ms=wall_clock_ms,
            dt_ms=scenario.dt_ms,
            sleep=sleep,
            open_connection=open_channel,
        )
        # Closes the sink at the end, which flushes and checks delivery.
        stats = await _run_with_channel(simulation, channel, duration_s)
    _log.info(
        "simulation finished",
        extra={
            "fields": {
                "steps": stats.steps,
                "emitted": stats.emitted,
                "dropped": stats.dropped,
                "delivered": sink.delivered,
            }
        },
    )
    return KafkaRunReport(stats=stats, registered=registered, delivered=sink.delivered)

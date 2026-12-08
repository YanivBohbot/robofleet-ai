"""`--sink kafka`: register the scenario robots with the backend, then run on a KafkaSink.

Order matters: the producer is created only after every robot is registered, so no event is ever
published for a robot the registry does not know. Before the run, the topic is checked, so a
missing topic or an unreachable broker stops the simulator at once instead of after the run.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass

import httpx
from confluent_kafka import Producer

from . import __version__
from .config import KafkaModeConfig
from .engine import RunStats, Simulation, run_correlation_id
from .kafka_sink import KafkaSink, ProducerPort, producer_config
from .logs import correlation_id_var, get_logger
from .registration import (
    RegisteredRobot,
    RetryPolicy,
    Sleep,
    register_robots,
    registrations_from_scenario,
)
from .scenario import Scenario

HTTP_TIMEOUT_S = 10.0

ProducerFactory = Callable[[str, str], ProducerPort]

_log = get_logger("kafka_mode")


@dataclass(frozen=True)
class KafkaRunReport:
    stats: RunStats
    registered: list[RegisteredRobot]
    delivered: int


def _real_producer(bootstrap_servers: str, client_id: str) -> ProducerPort:
    return Producer(producer_config(bootstrap_servers, client_id))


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
) -> KafkaRunReport:
    """Raises RegistrationError or KafkaSinkError; the CLI turns them into one stderr line."""
    correlation_id = run_correlation_id(scenario)
    correlation_id_var.set(correlation_id)
    robots = registrations_from_scenario(scenario)

    # trust_env=False: no proxy or netrc from the environment between the simulator and its
    # backend, so the service-account credentials only go where SIM_API_BASE_URL says.
    async with httpx.AsyncClient(
        base_url=config.api_base_url,
        timeout=HTTP_TIMEOUT_S,
        transport=transport,
        trust_env=False,
    ) as client:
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
    )
    _log.info(
        "simulation started",
        extra={"fields": {"robots": len(registered), "duration_s": duration_s}},
    )
    stats = await simulation.run(duration_s)  # closes the sink, which flushes and checks delivery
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

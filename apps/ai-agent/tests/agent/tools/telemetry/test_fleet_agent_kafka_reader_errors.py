"""The Kafka reader never lets a raw exception reach Strands (no broker needed).

A failing consumer double stands in for `AIOKafkaConsumer`: whatever it raises, on start, during
the scan or on stop, `read_window` raises `TelemetryUnavailableError` with the class name only.
"""

import asyncio
from typing import Any, cast

import pytest
from aiokafka import AIOKafkaConsumer

from robofleet_fleet_agent.agent.tools.data_sources import TelemetryUnavailableError
from robofleet_fleet_agent.agent.tools.telemetry.kafka_reader import KafkaTelemetryReader


class _FailingConsumer:
    def __init__(self, *, on_start: Exception | None = None, on_stop: Exception | None = None):
        self.on_start = on_start
        self.on_stop = on_stop
        self.stopped = False

    async def start(self) -> None:
        if self.on_start is not None:
            raise self.on_start

    async def topics(self) -> set[str]:
        return {"robot.telemetry.v1"}

    @property
    def _client(self) -> Any:
        raise RuntimeError("broker 10.0.0.7:9092 said something internal")

    async def stop(self) -> None:
        self.stopped = True
        if self.on_stop is not None:
            raise self.on_stop


def _reader(consumer: _FailingConsumer) -> KafkaTelemetryReader:
    return KafkaTelemetryReader(
        "127.0.0.1:9092",
        consumer_factory=lambda _servers, _timeout: cast(AIOKafkaConsumer, consumer),
    )


@pytest.mark.parametrize(
    ("consumer", "expected"),
    [
        (_FailingConsumer(on_start=OSError("connect to 10.0.0.7 refused")), "OSError"),
        (_FailingConsumer(), "RuntimeError"),  # unexpected error during the scan
        # stop() fails too: its error replaces the scan error, still mapped
        (_FailingConsumer(on_stop=ValueError("stop failed at 10.0.0.7")), "ValueError"),
    ],
)
def test_any_error_becomes_unavailable_with_the_class_name_only(
    consumer: _FailingConsumer, expected: str
) -> None:
    with pytest.raises(TelemetryUnavailableError) as raised:
        asyncio.run(_reader(consumer).read_window("rbt-sim-amr-0002", 5))
    assert str(raised.value) == expected
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__
    assert consumer.stopped  # stop() always runs


def test_a_failing_stop_after_a_clean_start_is_mapped_too(monkeypatch: pytest.MonkeyPatch) -> None:
    consumer = _FailingConsumer(on_start=None, on_stop=ValueError("stop failed at 10.0.0.7"))

    async def scan_nothing(*_args: Any) -> None:
        return None

    reader = _reader(consumer)
    monkeypatch.setattr(reader, "_scan", scan_nothing)
    with pytest.raises(TelemetryUnavailableError) as raised:
        asyncio.run(reader.read_window("rbt-sim-amr-0002", 5))
    assert str(raised.value) == "ValueError"

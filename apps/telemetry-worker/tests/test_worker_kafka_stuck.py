"""A Kafka client that is stuck for good must end the worker, never freeze it.

The library (AIOConsumer) is faked: any of its calls can be made to never return, which is what
librdkafka does after a Kafka stall (README, "When the Kafka client is stuck"). The real client, on
a paused broker, is covered by test_telemetry_integration.py.
"""

import asyncio
import logging
import os
from collections.abc import Callable, Coroutine
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from confluent_kafka import KafkaError, KafkaException, TopicPartition
from worker_fakes import (
    TOPIC,
    FakeDeadLetters,
    FakeHistory,
    FakeStore,
    fixed_now,
    telemetry_event,
)

from robofleet_telemetry_worker import __main__ as entry
from robofleet_telemetry_worker.config import WorkerSettings
from robofleet_telemetry_worker.consume_loop import TelemetryWorker
from robofleet_telemetry_worker.external_systems import CommitError
from robofleet_telemetry_worker.kafka_consumer import (
    KafkaConsumerError,
    KafkaTelemetryConsumer,
    consumer_config,
)
from robofleet_telemetry_worker.record_processor import RecordProcessor
from robofleet_telemetry_worker.worker_options import WorkerOptions

PARTITION = TopicPartition(TOPIC, 0)
KEY = (TOPIC, 0)
DEADLINE_S = 0.05


class _Message:
    def __init__(self, offset: int, error: KafkaError | None = None) -> None:
        self._offset, self._error = offset, error

    def error(self) -> KafkaError | None:
        return self._error

    def topic(self) -> str:
        return TOPIC

    def partition(self) -> int:
        return 0

    def offset(self) -> int:
        return self._offset

    def value(self) -> bytes:
        return telemetry_event(sequence=self._offset + 1)

    def key(self) -> bytes | None:
        return None

    def headers(self) -> None:
        return None


class FakeLibrary:
    """AIOConsumer: assigns one partition on the first consume, then serves `messages`."""

    def __init__(self) -> None:
        self.stuck: set[str] = set()  # the methods that never return
        self.calls: list[str] = []
        self.messages: list[_Message] = []
        self.connected = True  # False: list_topics finds no broker
        self.revoke_on_consume = 0  # the n-th consume (1-based) runs the revoke callback
        self.consumed = 0
        self.callbacks: dict[str, Any] = {}
        self.released = asyncio.Event()  # frees the stuck calls, for the end of the test

    async def _enter(self, method: str) -> None:
        self.calls.append(method)
        if method in self.stuck:
            await self.released.wait()

    async def subscribe(self, _topics: list[str], **callbacks: Any) -> None:
        self.callbacks = callbacks
        await self._enter("subscribe")

    async def consume(self, **_kwargs: Any) -> list[_Message]:
        self.consumed += 1
        await self._enter("consume")
        if self.consumed == 1:
            await self.callbacks["on_assign"](self, [PARTITION])
        if self.consumed == self.revoke_on_consume:
            # The real library waits for the callback, whatever it raises.
            await self.callbacks["on_revoke"](self, [PARTITION])
        batch, self.messages = self.messages, []
        return batch

    async def commit(self, **_kwargs: Any) -> list[TopicPartition]:
        await self._enter("commit")
        return []

    async def seek(self, _partition: TopicPartition) -> None:
        await self._enter("seek")

    async def position(self, partitions: list[TopicPartition]) -> list[TopicPartition]:
        await self._enter("position")
        return [TopicPartition(tp.topic, tp.partition, -1001) for tp in partitions]

    async def get_watermark_offsets(self, _tp: TopicPartition, **_kwargs: Any) -> tuple[int, int]:
        await self._enter("get_watermark_offsets")
        return (0, 0)

    async def committed(
        self, partitions: list[TopicPartition], **_kwargs: Any
    ) -> list[TopicPartition]:
        await self._enter("committed")
        return [TopicPartition(tp.topic, tp.partition, 0) for tp in partitions]

    async def list_topics(self, *_args: Any, **_kwargs: Any) -> object:
        await self._enter("list_topics")
        if not self.connected:
            raise KafkaException(KafkaError(KafkaError._TRANSPORT))
        return object()

    async def close(self) -> None:
        try:
            await self._enter("close")
        finally:
            # Like the real close(): even cancelled, it still waits for the stuck thread.
            if "close" in self.stuck:
                await self.released.wait()


@pytest.fixture
def library() -> FakeLibrary:
    return FakeLibrary()


def _run[T](library: FakeLibrary, scenario: Callable[[], Coroutine[Any, Any, T]]) -> T:
    """asyncio.run, but a scenario that hangs fails its test instead of blocking pytest."""

    async def bounded() -> T:
        task = asyncio.create_task(scenario())
        _done, hanging = await asyncio.wait({task}, timeout=3)
        library.released.set()
        if hanging:
            task.cancel()
            pytest.fail(f"still waiting after 3 s; library calls: {library.calls[-5:]}")
        return task.result()

    return asyncio.run(bounded())


def _consumer(library: FakeLibrary, **kwargs: Any) -> KafkaTelemetryConsumer:
    kwargs.setdefault("call_deadline_s", DEADLINE_S)
    return KafkaTelemetryConsumer(
        consumer_config("127.0.0.1:1", "g", "c"), factory=lambda _config: library, **kwargs
    )


def _worker(consumer: KafkaTelemetryConsumer, *, commit_every_records: int) -> TelemetryWorker:
    return TelemetryWorker(
        consumer,
        RecordProcessor(FakeStore(), clock=fixed_now),
        history=FakeHistory(),
        dead_letters=FakeDeadLetters(),
        stop=asyncio.Event(),
        options=WorkerOptions(commit_every_records=commit_every_records, commit_interval_s=3600.0),
    )


async def _no_assign(_partitions: list[tuple[str, int]]) -> None: ...


async def _no_revoke(_partitions: list[tuple[str, int]], _lost: bool) -> None: ...


# --- a call that never returns -------------------------------------------------------------------


@pytest.mark.parametrize("stuck_call", ["commit", "commit in a revoke", "consume"])
def test_a_call_that_never_returns_ends_the_worker_and_the_library_is_left_alone(
    library: FakeLibrary, stuck_call: str
) -> None:
    library.messages = [_Message(0)]
    library.stuck = {"consume" if stuck_call == "consume" else "commit"}
    if stuck_call == "commit in a revoke":
        library.revoke_on_consume = 2
    consumer = _consumer(library)
    worker = _worker(consumer, commit_every_records=1 if stuck_call == "commit" else 1000)

    async def scenario() -> None:
        with pytest.raises(KafkaConsumerError, match="did not return within"):
            await worker.run()  # its last commit must not wait behind the stuck call either
        await consumer.close()
        await consumer.close()

    _run(library, scenario)

    assert consumer.broken
    assert library.calls.count("commit") == (0 if stuck_call == "consume" else 1)
    assert library.calls[-1] == library.stuck.pop()  # nothing after the stuck call


def test_a_commit_after_a_stuck_call_fails_at_once_and_every_other_call_is_refused(
    library: FakeLibrary,
) -> None:
    library.stuck = {"commit"}
    consumer = _consumer(library)

    async def scenario() -> None:
        await consumer.start(_no_assign, _no_revoke)
        with pytest.raises(KafkaConsumerError):
            await consumer.commit({KEY: 1})
        library.calls.clear()
        with pytest.raises(CommitError, match="stuck"):
            await consumer.commit({KEY: 1})
        with pytest.raises(KafkaConsumerError, match="stuck"):
            await consumer.poll_batch()
        with pytest.raises(KafkaConsumerError, match="stuck"):
            await consumer.rewind({KEY: 1})

    _run(library, scenario)

    assert library.calls == []


@pytest.mark.parametrize(
    "method", ["subscribe", "seek", "position", "get_watermark_offsets", "committed", "list_topics"]
)
def test_every_other_library_call_has_the_deadline_too(library: FakeLibrary, method: str) -> None:
    library.stuck = {method}
    consumer = _consumer(library, idle_probe_after_s=0.0)

    async def scenario() -> None:
        await consumer.start(_no_assign, _no_revoke)
        await consumer.poll_batch()
        await consumer.caught_up()
        await consumer.rewind({KEY: 1})

    with pytest.raises(KafkaConsumerError, match=rf"{method}\(\) did not return within"):
        _run(library, scenario)
    assert consumer.broken


def test_a_close_that_never_returns_is_left_behind(library: FakeLibrary) -> None:
    library.stuck = {"close"}
    consumer = _consumer(library)

    async def scenario() -> None:
        await consumer.start(_no_assign, _no_revoke)
        await consumer.close()

    _run(library, scenario)

    assert consumer.broken  # the entry point must not wait for its thread


def test_a_slow_call_within_the_deadline_changes_nothing(library: FakeLibrary) -> None:
    library.stuck = {"commit"}
    consumer = _consumer(library, call_deadline_s=2.0)

    async def scenario() -> None:
        await consumer.start(_no_assign, _no_revoke)
        asyncio.get_running_loop().call_later(0.1, library.released.set)
        await consumer.commit({KEY: 1})
        await consumer.close()

    _run(library, scenario)

    assert not consumer.broken
    assert library.calls[-1] == "close"


# --- nothing arrives any more: is it Kafka, or this client? ---------------------------------------


class _Probed:
    """A consumer polled once per second of a fake clock, 60 s idle limit, 60 s to come back."""

    def __init__(self, library: FakeLibrary) -> None:
        self.library = library
        self.now = 0.0
        self.kafka_up = True
        self.asked_other_client = 0
        self.consumer = _consumer(
            library,
            call_deadline_s=60.0,
            idle_probe_after_s=60.0,
            kafka_answers=self._kafka_answers,
            monotonic=lambda: self.now,
        )

    def _kafka_answers(self, _config: dict[str, Any], _topic: str) -> bool:
        self.asked_other_client += 1
        return self.kafka_up

    async def start(self) -> None:
        await self.consumer.start(_no_assign, _no_revoke)

    async def poll_for(self, seconds: int) -> None:
        for _ in range(seconds):
            self.now += 1
            await self.consumer.poll_batch()

    @property
    def probes(self) -> int:
        return self.library.calls.count("list_topics")


def test_a_consumer_cut_off_while_kafka_answers_others_is_given_up(library: FakeLibrary) -> None:
    probed = _Probed(library)
    library.connected = False

    async def scenario() -> None:
        await probed.start()
        await probed.poll_for(100)  # idle, and cut off, but it still may come back
        assert not probed.consumer.broken
        with pytest.raises(KafkaConsumerError, match="Kafka answers another client"):
            await probed.poll_for(100)
        await probed.consumer.close()

    _run(library, scenario)

    assert probed.consumer.broken
    assert "close" not in library.calls


def test_a_kafka_outage_is_waited_out_even_a_long_one(library: FakeLibrary) -> None:
    probed = _Probed(library)

    async def scenario() -> None:
        await probed.start()
        library.connected = False
        for _ in range(4):  # 45 s where Kafka answers only the other client, then an outage again
            probed.kafka_up = True
            await probed.poll_for(45)
            probed.kafka_up = False
            await probed.poll_for(600)
        # Kafka is back; this client reconnects 15 s later (librdkafka's reconnect backoff).
        probed.kafka_up = True
        await probed.poll_for(15)
        library.connected = True
        await probed.poll_for(300)

    _run(library, scenario)

    assert not probed.consumer.broken


def test_a_quiet_topic_on_a_healthy_kafka_never_ends_the_worker(library: FakeLibrary) -> None:
    probed = _Probed(library)

    async def scenario() -> None:
        await probed.start()
        await probed.poll_for(600)

    _run(library, scenario)

    assert probed.probes == 10  # one cheap question per idle minute
    assert probed.asked_other_client == 0


def test_records_postpone_the_probe_but_consumer_errors_do_not(library: FakeLibrary) -> None:
    probed = _Probed(library)

    async def scenario() -> tuple[int, int]:
        await probed.start()
        for offset in range(120):
            library.messages = [_Message(offset)]
            await probed.poll_for(1)
        with_records = probed.probes
        for offset in range(120):
            library.messages = [_Message(offset, KafkaError(KafkaError._ALL_BROKERS_DOWN))]
            await probed.poll_for(1)
        return with_records, probed.probes

    assert _run(library, scenario) == (0, 2)


def test_a_failed_probe_closes_the_liveness_gate_and_a_good_one_leaves_it_alone(
    library: FakeLibrary,
) -> None:
    probed = _Probed(library)

    async def scenario() -> list[bool]:
        await probed.start()
        answers = []
        await probed.poll_for(61)  # one good probe
        answers.append(await probed.consumer.caught_up())
        library.connected = probed.kafka_up = False
        await probed.poll_for(61)
        answers.append(await probed.consumer.caught_up())
        library.connected = probed.kafka_up = True
        await probed.poll_for(61)
        answers.append(await probed.consumer.caught_up())
        return answers

    assert _run(library, scenario) == [True, False, True]


# --- the entry point: the process really ends ----------------------------------------------------


class _Store(FakeStore):
    async def check(self) -> None: ...


class _History(FakeHistory):
    async def check(self) -> None: ...


class _DeadLetters(FakeDeadLetters):
    async def ensure_topic(self) -> None: ...

    def start(self) -> None: ...


class _HardExit(BaseException):
    """Stands for os._exit: ends the test's run() at that point."""


class _Entry:
    def __init__(self) -> None:
        self.store, self.history, self.dead_letters = _Store(), _History(), _DeadLetters()
        self.exit_codes: list[int] = []
        self.closed_at_exit: list[bool] = []

    def exit(self, code: int) -> None:
        self.exit_codes.append(code)
        self.closed_at_exit = self.closed
        raise _HardExit

    @property
    def closed(self) -> list[bool]:
        return [self.store.closed, self.history.closed, self.dead_letters.closed]


@pytest.fixture
def fake_entry(monkeypatch: pytest.MonkeyPatch, library: FakeLibrary, tmp_path: Path) -> _Entry:
    fakes = _Entry()
    monkeypatch.setenv("WORKER_HEALTH_FILE", str(tmp_path / "health"))
    monkeypatch.setenv("TELEMETRY_COMMIT_EVERY_RECORDS", "1")
    monkeypatch.setattr(entry, "RedisLiveStateStore", lambda *_a, **_k: fakes.store)
    monkeypatch.setattr(entry, "MongoHistoryStore", lambda *_a, **_k: fakes.history)
    monkeypatch.setattr(entry, "KafkaDeadLetterProducer", lambda *_a, **_k: fakes.dead_letters)
    monkeypatch.setattr(
        entry,
        "KafkaTelemetryConsumer",
        partial(KafkaTelemetryConsumer, factory=lambda _config: library),
    )
    monkeypatch.setattr(entry, "CALL_DEADLINE_S", DEADLINE_S)
    monkeypatch.setattr(entry, "CLOSE_TIMEOUT_S", 0.2)
    monkeypatch.setattr(os, "_exit", fakes.exit)
    # The real one would close pytest's own log handlers.
    monkeypatch.setattr(logging, "shutdown", lambda: None)
    return fakes


def _run_entry(library: FakeLibrary) -> int:
    return _run(library, lambda: entry.run(WorkerSettings(), "test-only-password"))


def test_a_stuck_client_closes_the_stores_then_leaves_with_code_1(
    library: FakeLibrary, fake_entry: _Entry
) -> None:
    library.messages = [_Message(0)]
    library.stuck = {"commit"}

    with pytest.raises(_HardExit):
        _run_entry(library)

    assert fake_entry.exit_codes == [1]
    assert fake_entry.closed_at_exit == [True, True, True]


def test_a_store_that_cannot_close_does_not_keep_the_process_alive(
    library: FakeLibrary, fake_entry: _Entry, monkeypatch: pytest.MonkeyPatch
) -> None:
    library.messages = [_Message(0)]
    library.stuck = {"commit"}

    async def never() -> None:
        await library.released.wait()

    monkeypatch.setattr(fake_entry.dead_letters, "close", never)

    with pytest.raises(_HardExit):
        _run_entry(library)

    assert fake_entry.exit_codes == [1]
    assert fake_entry.closed_at_exit == [True, True, False]


def test_an_ordinary_failure_still_returns_its_exit_code(
    library: FakeLibrary, fake_entry: _Entry
) -> None:
    library.messages = [_Message(0, KafkaError(KafkaError._FATAL, "fenced", True))]

    assert _run_entry(library) == 1
    assert fake_entry.exit_codes == []
    assert fake_entry.closed == [True, True, True]
    assert library.calls[-1] == "close"

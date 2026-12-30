"""Telemetry worker against a real broker, a real Redis and a real MongoDB (Testcontainers,
needs Docker).

    uv run pytest -m integration -k telemetry

Images match infrastructure/compose: `apache/kafka:4.4.0` (generic DockerContainer, see the
simulator's test_kafka_integration.py and ADR-0013 finding 8), `redis:8.12.2-alpine` with
`--requirepass`, so password auth is exercised, and `mongo:8.0.40 --noscripting`, prepared by the
setup command (`apply_all`), so the worker logs in as the insert-only `telemetry_writer`. All are
published on 127.0.0.1 only.

Each test uses its own topic and consumer group, so tests do not see each other's records. The
`telemetry.samples` collection is emptied before each test that reads it. Each in-process worker
dead-letters to its own topic (`<topic>.dlq`, Phase 2 step H4); the worker processes use the real
`dlq.telemetry-ingest`, created like compose's kafka-init does.
"""

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
import redis
from confluent_kafka import Consumer, KafkaError, KafkaException, Producer, TopicPartition
from confluent_kafka.admin import AdminClient, NewTopic  # type: ignore[attr-defined]
from jsonschema import Draft202012Validator
from pymongo import MongoClient
from pymongo.errors import PyMongoError
from referencing import Registry, Resource
from testcontainers.core.container import DockerContainer
from worker_fakes import EXAMPLES, heartbeat_event, telemetry_event

from robofleet_contracts.common_v1_schema import ConnectivityState
from robofleet_simulator.engine import Simulation
from robofleet_simulator.event_outputs import InMemorySink
from robofleet_simulator.scenario import load_scenario
from robofleet_telemetry_worker.consume_loop import TelemetryWorker
from robofleet_telemetry_worker.external_systems import (
    ConnectivityChange,
    ConnectivityResult,
    DocumentFailure,
    StoreRejectedError,
    StoreUnavailableError,
    WorkerFatalError,
    WriteResult,
)
from robofleet_telemetry_worker.kafka_consumer import (
    TELEMETRY_TOPIC,
    KafkaTelemetryConsumer,
    consumer_config,
    kafka_answers,
)
from robofleet_telemetry_worker.live_state_update import LiveUpdate, epoch_ms, event_digest
from robofleet_telemetry_worker.mongo_setup import DEFAULT_HISTORY_TTL_S, apply_all
from robofleet_telemetry_worker.mongo_store import (
    PERMANENT_DOCUMENT_CODES,
    MongoHistoryStore,
    create_mongo_client,
)
from robofleet_telemetry_worker.record_processor import Outcome, RecordProcessor
from robofleet_telemetry_worker.redis_store import (
    DEFAULT_DEDUPE_TTL_S,
    LAST_SEEN_KEY,
    RedisLiveStateStore,
    create_redis_client,
)
from robofleet_telemetry_worker.rejected_messages import (
    DEFAULT_DLQ_TOPIC,
    DLQ_HEADERS,
    KafkaDeadLetterProducer,
    producer_config,
)
from robofleet_telemetry_worker.robot_offline_monitor import LivenessMonitor
from robofleet_telemetry_worker.robot_offline_rules import LivenessSettings, LivenessTracker
from robofleet_telemetry_worker.worker_options import WorkerOptions

pytestmark = pytest.mark.integration

KAFKA_IMAGE = "apache/kafka:4.4.0"  # keep in step with infrastructure/compose/compose.yaml
REDIS_IMAGE = "redis:8.12.2-alpine"  # keep in step with infrastructure/compose/compose.yaml
REDIS_PASSWORD = "test-only-redis-password"
MONGO_IMAGE = "mongo:8.0.40"  # keep in step with infrastructure/compose/compose.yaml
MONGO_ROOT_PASSWORD = "test-only-mongo-root-password"
WRITER_PASSWORD = "test-only-telemetry-writer-password"
PARTITIONS = 3
Document = dict[str, Any]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _publish_on_loopback(container: DockerContainer, container_port: int, host_port: int) -> None:
    # with_bind_ports() would bind 0.0.0.0; docker-py accepts a (host_ip, host_port) tuple.
    cast(dict[str, Any], container.ports)[f"{container_port}/tcp"] = ("127.0.0.1", host_port)


@dataclass
class Kafka:
    container: DockerContainer
    address: str

    @contextmanager
    def paused(self) -> Iterator[None]:
        """Freeze the broker: its connections stay open, but nothing answers."""
        wrapped = self.container.get_wrapped_container()
        wrapped.pause()
        try:
            yield
        finally:
            wrapped.unpause()


@pytest.fixture(scope="module")
def kafka() -> Iterator[Kafka]:
    port = _free_port()
    container = DockerContainer(KAFKA_IMAGE).with_envs(
        KAFKA_NODE_ID="1",
        KAFKA_PROCESS_ROLES="broker,controller",
        KAFKA_LISTENERS=f"PLAINTEXT://:{port},CONTROLLER://:9093",
        KAFKA_ADVERTISED_LISTENERS=f"PLAINTEXT://127.0.0.1:{port}",
        KAFKA_LISTENER_SECURITY_PROTOCOL_MAP="CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT",
        KAFKA_CONTROLLER_LISTENER_NAMES="CONTROLLER",
        KAFKA_CONTROLLER_QUORUM_VOTERS="1@localhost:9093",
        KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR="1",
        KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR="1",
        KAFKA_TRANSACTION_STATE_LOG_MIN_ISR="1",
        KAFKA_SHARE_COORDINATOR_STATE_TOPIC_REPLICATION_FACTOR="1",
        KAFKA_SHARE_COORDINATOR_STATE_TOPIC_MIN_ISR="1",
        KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS="0",
        KAFKA_AUTO_CREATE_TOPICS_ENABLE="false",
        KAFKA_HEAP_OPTS="-Xms256m -Xmx512m",
    )
    _publish_on_loopback(container, port, port)
    with container:
        address = f"127.0.0.1:{port}"
        admin = AdminClient({"bootstrap.servers": address})
        deadline = time.monotonic() + 90
        while True:
            try:
                admin.list_topics(timeout=2)
                break
            except KafkaException:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
        yield Kafka(container, address)


@pytest.fixture(scope="module")
def bootstrap(kafka: Kafka) -> str:
    return kafka.address


@pytest.fixture(scope="module")
def redis_url() -> Iterator[str]:
    port = _free_port()
    container = DockerContainer(REDIS_IMAGE).with_command(
        ["redis-server", "--requirepass", REDIS_PASSWORD, "--save", "", "--appendonly", "no"]
    )
    _publish_on_loopback(container, 6379, port)
    with container:
        client = redis.Redis(host="127.0.0.1", port=port, password=REDIS_PASSWORD)
        deadline = time.monotonic() + 30
        while True:
            try:
                client.ping()
                break
            except redis.RedisError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
        client.close()
        yield f"redis://127.0.0.1:{port}"


@dataclass
class Mongo:
    container: DockerContainer
    admin_url: str
    url: str  # no credentials: the worker's TELEMETRY_MONGO_URL

    def samples(self) -> list[Document]:
        with MongoClient[Document](self.admin_url, tz_aware=True) as client:
            return list(client.telemetry.samples.find({}, {"_id": 0}))

    def clear(self) -> None:
        with MongoClient[Document](self.admin_url) as client:
            client.telemetry.samples.delete_many({})

    def wait_until_up(self, timeout_s: float = 90) -> None:
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                with MongoClient[Document](self.admin_url, serverSelectionTimeoutMS=2_000) as c:
                    c.admin.command("ping")
                    c.admin.command("usersInfo", "robofleet")  # the root user exists
                return
            except PyMongoError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(1)


@pytest.fixture(scope="module")
def mongo() -> Iterator[Mongo]:
    port = _free_port()
    container = (
        DockerContainer(MONGO_IMAGE)
        .with_envs(
            MONGO_INITDB_ROOT_USERNAME="robofleet", MONGO_INITDB_ROOT_PASSWORD=MONGO_ROOT_PASSWORD
        )
        .with_command("--noscripting")
    )
    _publish_on_loopback(container, 27017, port)
    with container:
        store = Mongo(
            container=container,
            admin_url=f"mongodb://robofleet:{MONGO_ROOT_PASSWORD}@127.0.0.1:{port}/?authSource=admin",
            url=f"mongodb://127.0.0.1:{port}",
        )
        store.wait_until_up()
        apply_all(store.admin_url, WRITER_PASSWORD, DEFAULT_HISTORY_TTL_S)
        yield store


_MONGO_URL: list[str] = []  # set by the autouse fixture below, read by _RunningWorker


@pytest.fixture(autouse=True)
def _worker_mongo(mongo: Mongo) -> Iterator[None]:
    """Every worker of this module writes its history to the module's MongoDB."""
    mongo.clear()
    _MONGO_URL[:] = [mongo.url]
    yield
    _MONGO_URL.clear()


@pytest.fixture
def sync_redis(redis_url: str) -> Iterator["redis.Redis"]:
    client = redis.Redis.from_url(redis_url, password=REDIS_PASSWORD, decode_responses=True)
    client.flushall()
    yield client
    client.close()


def _create_topic(bootstrap: str, name: str, partitions: int = PARTITIONS) -> None:
    admin = AdminClient({"bootstrap.servers": bootstrap})
    futures = admin.create_topics([NewTopic(name, num_partitions=partitions, replication_factor=1)])
    futures[name].result(timeout=30)


def _ensure_topic(bootstrap: str, name: str, partitions: int = PARTITIONS) -> None:
    if name not in AdminClient({"bootstrap.servers": bootstrap}).list_topics(timeout=10).topics:
        _create_topic(bootstrap, name, partitions)


def _ensure_dlq_topic(bootstrap: str, name: str = DEFAULT_DLQ_TOPIC) -> None:
    """As compose's kafka-init: one partition (the retention does not matter in a test)."""
    _ensure_topic(bootstrap, name, partitions=1)


def _produce(bootstrap: str, topic: str, events: list[bytes]) -> None:
    producer = Producer({"bootstrap.servers": bootstrap, "acks": "all", "enable.idempotence": True})
    for value in events:
        try:
            key = json.loads(value)["aggregate_id"]
        except ValueError:
            key = "rbt-garbage"
        producer.produce(topic, value, key)
    assert producer.flush(30) == 0


def _committed(bootstrap: str, group: str, topic: str, partitions: int = PARTITIONS) -> int:
    """Sum of the committed offsets of a group over the topic's partitions (-1001 = none -> 0)."""
    consumer = Consumer({"bootstrap.servers": bootstrap, "group.id": group})
    try:
        offsets = consumer.committed(
            [TopicPartition(topic, p) for p in range(partitions)], timeout=10
        )
    finally:
        consumer.close()
    return sum(max(tp.offset, 0) for tp in offsets)


class _NeverCommits(KafkaTelemetryConsumer):
    """Simulates a crash after the Redis writes and before any commit."""

    async def commit(self, offsets: dict[tuple[str, int], int]) -> None:
        return None


class _RunningWorker:
    """One worker (real adapters) running as a task; several can share one event loop."""

    def __init__(
        self,
        bootstrap: str,
        redis_url: str,
        *,
        topic: str,
        group: str,
        commit_fails: bool = False,
        options: WorkerOptions | None = None,
        dlq_topic: str | None = None,
        create_dlq_topic: bool = True,
        dlq_delivery_timeout_ms: int = 5_000,
        liveness: LivenessSettings | None = None,
        batch_size: int = 100,
    ) -> None:
        self.dlq_topic = dlq_topic or f"{topic}.dlq"
        if create_dlq_topic:
            _ensure_dlq_topic(bootstrap, self.dlq_topic)
        self.dead_letters = KafkaDeadLetterProducer(
            producer_config(
                bootstrap,
                f"it-dlq-{uuid.uuid4().hex[:8]}",
                delivery_timeout_ms=dlq_delivery_timeout_ms,
            ),
            topic=self.dlq_topic,
            group_id=group,
            delivery_timeout_s=dlq_delivery_timeout_ms / 1000,
        )
        self.store = RedisLiveStateStore(create_redis_client(redis_url, REDIS_PASSWORD))
        self.history = MongoHistoryStore(create_mongo_client(_MONGO_URL[0], WRITER_PASSWORD))
        consumer_class = _NeverCommits if commit_fails else KafkaTelemetryConsumer
        self.consumer = consumer_class(
            consumer_config(bootstrap, group, f"it-{uuid.uuid4().hex[:8]}"),
            topic=topic,
            batch_size=batch_size,
            poll_timeout_s=0.2,
        )
        self.stop_event = asyncio.Event()
        # H5: a monitor measured on every poll (interval 0), so a test waits less.
        self.monitor = (
            None
            if liveness is None
            else LivenessMonitor(LivenessTracker(liveness), self.store, interval_s=0.0)
        )
        # Large thresholds: the only commits are the shutdown and revoke ones, so counts are exact.
        options = options or WorkerOptions(commit_every_records=10_000, commit_interval_s=3600.0)
        self.worker = TelemetryWorker(
            self.consumer,
            RecordProcessor(self.store),
            history=self.history,
            dead_letters=self.dead_letters,
            stop=self.stop_event,
            options=options,
            liveness=self.monitor,
        )
        self.task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self.task = asyncio.create_task(self.worker.run())

    async def wait_until(self, condition: Callable[[], bool], timeout_s: float = 60.0) -> None:
        assert self.task is not None
        for _ in range(int(timeout_s / 0.1)):
            if condition():
                return
            if self.task.done():
                self.task.result()  # re-raise the worker's error
                pytest.fail("worker stopped early")
            await asyncio.sleep(0.1)
        pytest.fail(f"worker did not reach the expected state: {dict(self.worker.counts)}")

    async def stop(self) -> None:
        assert self.task is not None
        try:
            self.stop_event.set()
            await asyncio.wait_for(self.task, timeout=30)
        finally:
            await self._close()

    async def stop_after_failure(self) -> None:
        """Like stop(), for a worker whose task ended with an error the test already checked."""
        assert self.task is not None
        try:
            self.stop_event.set()
            await asyncio.wait_for(asyncio.gather(self.task, return_exceptions=True), timeout=30)
        finally:
            await self._close()

    async def _close(self) -> None:
        await self.consumer.close()
        await self.dead_letters.close()
        await self.store.close()
        await self.history.close()


async def _run_worker(
    bootstrap: str,
    redis_url: str,
    *,
    topic: str,
    group: str,
    until: Callable[[TelemetryWorker], bool],
    commit_fails: bool = False,
) -> TelemetryWorker:
    """Run the real adapters until `until(worker)`, then stop gracefully (final commit)."""
    running = _RunningWorker(
        bootstrap, redis_url, topic=topic, group=group, commit_fails=commit_fails
    )
    running.start()
    try:
        await running.wait_until(lambda: until(running.worker))
    finally:
        await running.stop()
    return running.worker


def _processed(worker: TelemetryWorker) -> int:
    return sum(worker.counts.values())


def _live_validator() -> Draft202012Validator:
    schemas = EXAMPLES.parent / "schemas"
    docs = [json.loads(p.read_text(encoding="utf-8")) for p in schemas.rglob("*.schema.json")]
    registry: Registry[Any] = Registry().with_resources(
        (doc["$id"], Resource.from_contents(doc)) for doc in docs
    )
    schema = json.loads((schemas / "read-models" / "live.v1.schema.json").read_text("utf-8"))
    return Draft202012Validator(schema, registry=registry)


# --- Lua script on a real Redis ----------------------------------------------------------------


def _update(sequence: int, robot_id: str = "rbt-lua", **fields: Any) -> LiveUpdate:
    return LiveUpdate(
        robot_id=robot_id,
        sequence=sequence,
        occurred_at_ms=fields.get("at_ms", 1_000),
        set_fields=dict(fields.get("set", {})),
        delete_fields=tuple(fields.get("delete", ())),
        last_seen_score_ms=fields.get("score"),
        boot_epoch=fields.get("epoch", 0),
    )


A, S = WriteResult.APPLIED, WriteResult.STALE
NEW, OLD = WriteResult.APPLIED_NEW_EPOCH, WriteResult.STALE_OLD_EPOCH


def test_lua_script_guards_the_sequence_atomically(
    redis_url: str, sync_redis: "redis.Redis"
) -> None:
    big = 2**53  # beyond exact doubles: the script compares decimal strings, not Lua numbers

    async def scenario() -> list[WriteResult]:
        store = RedisLiveStateStore(create_redis_client(redis_url, REDIS_PASSWORD))
        try:
            await store.check()
            return [
                await store.apply(
                    _update(5, set={"x_m": "1.0", "temperature_c": "40.0"}), _event_id()
                ),
                await store.apply(_update(5, set={"x_m": "9.0"}), _event_id()),  # replay
                await store.apply(_update(4, set={"x_m": "9.0"}), _event_id()),  # older
                await store.apply(
                    _update(10, set={"x_m": "2.0"}, delete=["temperature_c"]), _event_id()
                ),
                await store.apply(
                    _update(9, set={"x_m": "9.0"}), _event_id()
                ),  # "9" > "10" as text only
                await store.apply(_update(big, score=2_000), _event_id()),
                await store.apply(_update(big + 1, score=1_000), _event_id()),  # ZADD GT keeps 2000
                await store.apply(_update(big, set={"x_m": "9.0"}), _event_id()),
            ]
        finally:
            await store.close()

    results = asyncio.run(scenario())
    assert results == [A, S, S, A, S, A, A, S]
    state = sync_redis.hgetall("live:v1:robot:rbt-lua")
    # last_sequence is written by the script from the guarded value.
    assert state == {"last_sequence": str(big + 1), "last_boot_epoch": "0", "x_m": "2.0"}
    assert sync_redis.zscore(LAST_SEEN_KEY, "rbt-lua") == 2_000


def _apply_all(redis_url: str, updates: list[LiveUpdate]) -> list[WriteResult]:
    async def scenario() -> list[WriteResult]:
        store = RedisLiveStateStore(create_redis_client(redis_url, REDIS_PASSWORD))
        try:
            return [await store.apply(update, _event_id()) for update in updates]
        finally:
            await store.close()

    return asyncio.run(scenario())


BOOT_1, BOOT_2 = 1_796_981_400_000, 1_796_981_460_000


def test_lua_script_lets_a_newer_boot_epoch_win_and_restart_the_sequence(
    redis_url: str, sync_redis: "redis.Redis"
) -> None:
    results = _apply_all(
        redis_url,
        [
            _update(50, epoch=BOOT_1, set={"x_m": "1.0"}),
            _update(0, epoch=BOOT_2, set={"x_m": "2.0"}),  # restart: back to 0, newer epoch
            _update(1, epoch=BOOT_2, set={"x_m": "3.0"}),  # same epoch: plain sequence guard
            _update(1, epoch=BOOT_2, set={"x_m": "9.0"}),  # same-epoch replay
            _update(51, epoch=BOOT_1, set={"x_m": "9.0"}),  # old-epoch replay, higher sequence
        ],
    )
    assert results == [A, NEW, A, S, OLD]
    assert sync_redis.hgetall("live:v1:robot:rbt-lua") == {
        "last_sequence": "1",
        "last_boot_epoch": str(BOOT_2),
        "x_m": "3.0",
    }


def test_lua_script_reads_a_missing_boot_epoch_as_epoch_zero(
    redis_url: str, sync_redis: "redis.Redis"
) -> None:
    # A hash written before ADR-0018 has no last_boot_epoch field at all.
    sync_redis.hset("live:v1:robot:rbt-lua", mapping={"last_sequence": "500", "x_m": "1.0"})
    results = _apply_all(
        redis_url,
        [
            _update(600),  # a producer without an epoch: epoch 0 vs epoch 0, sequence guard
            _update(3, epoch=BOOT_1, set={"x_m": "2.0"}),  # the first epoch'd event wins at once
            _update(700, set={"x_m": "9.0"}),  # then epoch 0 is an older epoch: refused
        ],
    )
    assert results == [A, NEW, OLD]
    state = sync_redis.hgetall("live:v1:robot:rbt-lua")
    assert (state["last_sequence"], state["last_boot_epoch"], state["x_m"]) == (
        "3",
        str(BOOT_1),
        "2.0",
    )


def test_lua_script_compares_boot_epochs_as_exact_decimal_strings(
    redis_url: str, sync_redis: "redis.Redis"
) -> None:
    top = 2**53 - 1  # the contract maximum, beyond float-safe arithmetic once incremented
    results = _apply_all(
        redis_url,
        [
            _update(5, epoch=9),
            _update(0, epoch=10),  # "10" > "9": length first, not text order
            _update(1, epoch=top - 1),
            _update(0, epoch=top),
            _update(99, epoch=top - 1),
        ],
    )
    assert results == [A, NEW, NEW, NEW, OLD]
    assert sync_redis.hget("live:v1:robot:rbt-lua", "last_boot_epoch") == str(top)


def test_lua_script_moves_last_seen_back_with_a_newer_boot_epoch(
    redis_url: str, sync_redis: "redis.Redis"
) -> None:
    # The restarted simulator replays its scenario clock, so its event times can be OLDER than the
    # stored ones. Within one epoch ZADD GT still holds; a new epoch drops the old score first.
    def score() -> float | None:
        return sync_redis.zscore(LAST_SEEN_KEY, "rbt-lua")

    _apply_all(redis_url, [_update(10, epoch=BOOT_1, score=9_000)])
    assert score() == 9_000
    # Telemetry first (the simulator sends it before the heartbeat): the old score is dropped.
    assert _apply_all(redis_url, [_update(0, epoch=BOOT_2)]) == [NEW]
    assert score() is None
    assert _apply_all(redis_url, [_update(1, epoch=BOOT_2, score=1_000)]) == [A]
    assert score() == 1_000
    assert _apply_all(redis_url, [_update(2, epoch=BOOT_2, score=500)]) == [A]
    assert score() == 1_000  # same epoch: GT, never back
    # A new epoch that starts with a heartbeat replaces the score at once.
    assert _apply_all(redis_url, [_update(0, epoch=BOOT_2 + 1, score=200)]) == [NEW]
    assert score() == 200
    assert _apply_all(redis_url, [_update(5, epoch=BOOT_1, score=99_000)]) == [OLD]
    assert score() == 200


def test_lua_script_reports_a_stale_sequence_with_a_newer_event_time(
    redis_url: str, sync_redis: "redis.Redis"
) -> None:
    async def scenario() -> list[WriteResult]:
        store = RedisLiveStateStore(create_redis_client(redis_url, REDIS_PASSWORD))
        try:
            seen = {"last_seen_at": "1970-01-01T00:00:10Z"}  # 10_000 ms
            return [
                await store.apply(_update(50, at_ms=10_000, set=seen), _event_id()),
                await store.apply(
                    _update(40, at_ms=9_000), _event_id()
                ),  # out of order: plain stale
                await store.apply(
                    _update(3, at_ms=20_000), _event_id()
                ),  # newer event, lower sequence
            ]
        finally:
            await store.close()

    assert asyncio.run(scenario()) == [A, S, WriteResult.STALE_NEWER_EVENT_TIME]
    assert sync_redis.hget("live:v1:robot:rbt-lua", "last_sequence") == "50"


def test_lua_script_refuses_wrong_key_types_before_any_write(
    redis_url: str, sync_redis: "redis.Redis"
) -> None:
    sync_redis.set("live:v1:robot:rbt-wrong", "not a hash")
    sync_redis.set(LAST_SEEN_KEY, "not a zset")

    async def scenario() -> list[str]:
        store = RedisLiveStateStore(create_redis_client(redis_url, REDIS_PASSWORD))
        errors = []
        try:
            for update in (
                _update(1, robot_id="rbt-wrong", set={"x_m": "1.0"}),
                _update(1, robot_id="rbt-fresh", set={"x_m": "1.0"}, score=5),  # heartbeat
                # Telemetry of a newer epoch also touches the ZSET (ZREM): checked first too.
                _update(0, robot_id="rbt-epoch", set={"x_m": "2.0"}, epoch=BOOT_2),
            ):
                try:
                    await store.apply(update, _event_id())
                except StoreRejectedError as error:
                    errors.append(str(error))
        finally:
            await store.close()
        return errors

    sync_redis.hset(
        "live:v1:robot:rbt-epoch",
        mapping={"last_sequence": "9", "last_boot_epoch": str(BOOT_1), "x_m": "1.0"},
    )
    errors = asyncio.run(scenario())
    assert len(errors) == 3
    assert all("WRONGTYPE" in error for error in errors)
    # Nothing half-applied: the heartbeat's hash was never created, the epoch hash is unchanged.
    assert sync_redis.exists("live:v1:robot:rbt-fresh") == 0
    assert sync_redis.hget("live:v1:robot:rbt-epoch", "last_boot_epoch") == str(BOOT_1)
    assert sync_redis.hget("live:v1:robot:rbt-epoch", "x_m") == "1.0"
    assert sync_redis.get("live:v1:robot:rbt-wrong") == "not a hash"


def test_lua_script_refuses_a_wrong_type_dedupe_key_before_any_write(
    redis_url: str, sync_redis: "redis.Redis"
) -> None:
    event_id = _event_id()
    sync_redis.rpush(f"dedupe:v1:rbt-wt:{event_id}", "not a string")

    async def scenario() -> list[str | None]:
        store = RedisLiveStateStore(create_redis_client(redis_url, REDIS_PASSWORD))
        try:
            done = await store.stored_digests([("rbt-wt", event_id)])
            with pytest.raises(StoreRejectedError, match="WRONGTYPE"):
                await store.apply(
                    _update(1, robot_id="rbt-wt", set={"x_m": "1.0"}, score=5), event_id
                )
            return done
        finally:
            await store.close()

    # The pre-check reads a wrong-type mark as "not done" (its GET answers WRONGTYPE, alone), so
    # the script sees it and refuses it.
    assert asyncio.run(scenario()) == [None]
    assert sync_redis.exists("live:v1:robot:rbt-wt") == 0
    assert sync_redis.zscore(LAST_SEEN_KEY, "rbt-wt") is None
    assert sync_redis.type(f"dedupe:v1:rbt-wt:{event_id}") == "list"


def test_lua_script_marks_the_event_done_on_every_verdict_with_its_ttl(
    redis_url: str, sync_redis: "redis.Redis"
) -> None:
    ids = [_event_id() for _ in range(4)]
    marks = [("rbt-lua", event_id) for event_id in ids]
    updates = [_update(5, epoch=BOOT_2), _update(4, epoch=BOOT_2), _update(9, epoch=BOOT_1)]

    async def scenario() -> tuple[list[WriteResult], list[str | None]]:
        store = RedisLiveStateStore(
            create_redis_client(redis_url, REDIS_PASSWORD), dedupe_ttl_s=300
        )
        try:
            before = await store.stored_digests(marks)
            assert before == [None] * 4
            results = [  # applied, stale, old epoch
                await store.apply(update, event_id.upper())  # the key lower-cases the id
                for update, event_id in zip(updates, ids, strict=False)
            ]
            return results, await store.stored_digests(marks)
        finally:
            await store.close()

    results, after = asyncio.run(scenario())
    assert results == [A, S, OLD]
    # The refused ones are marked too; the 4th was never applied. Each mark holds its digest.
    assert after == [*(event_digest(u) for u in updates), None]
    for event_id in ids[:3]:
        key = f"dedupe:v1:rbt-lua:{event_id}"
        assert 0 < sync_redis.ttl(key) <= 300
    # Sizing of TELEMETRY_DEDUPE_TTL_S (config.py): one mark's memory, measured.
    usage = sync_redis.memory_usage(f"dedupe:v1:rbt-lua:{ids[0]}")
    print(f"MEMORY USAGE of one dedupe key: {usage} bytes")
    assert usage is not None
    assert usage <= 150
    # The real cost, overhead and TTL entry included: used_memory before and after 10,000 marks.
    count = 10_000
    before = int(sync_redis.info("memory")["used_memory"])
    pipe = sync_redis.pipeline(transaction=False)
    for _ in range(count):
        pipe.set(f"dedupe:v1:rbt-wh1-001:{_event_id()}", "0" * 32, nx=True, ex=300)
    pipe.execute()
    per_key = (int(sync_redis.info("memory")["used_memory"]) - before) / count
    print(f"used_memory per dedupe key over {count} keys: {per_key:.1f} bytes")
    assert per_key <= 250  # measured about 185 (2026-12-22); the docs' sizing assumes it


def test_a_full_redis_is_retryable_and_writes_nothing(
    redis_url: str, sync_redis: "redis.Redis"
) -> None:
    """maxmemory with noeviction (the compose and Helm setting): writes answer OOM, which must stay
    StoreUnavailableError (retried, then a halt), never a record for the DLQ (decision D4)."""
    event_id = _event_id()

    async def scenario() -> list[str | None]:
        store = RedisLiveStateStore(create_redis_client(redis_url, REDIS_PASSWORD))
        try:
            with pytest.raises(StoreUnavailableError, match="OutOfMemoryError"):
                await store.apply(_update(1, robot_id="rbt-oom", set={"x_m": "1.0"}), event_id)
            return await store.stored_digests([("rbt-oom", event_id)])  # reads still work
        finally:
            await store.close()

    sync_redis.config_set("maxmemory-policy", "noeviction")
    sync_redis.config_set("maxmemory", "1")
    try:
        done = asyncio.run(scenario())
    finally:
        sync_redis.config_set("maxmemory", "0")
    assert done == [None]
    assert sync_redis.exists("live:v1:robot:rbt-oom", f"dedupe:v1:rbt-oom:{event_id}") == 0


def test_wrong_redis_password_fails_the_startup_check(redis_url: str) -> None:
    async def scenario() -> None:
        store = RedisLiveStateStore(create_redis_client(redis_url, "not-the-password"))
        try:
            await store.check()
        finally:
            await store.close()

    with pytest.raises(StoreUnavailableError, match="ping"):
        asyncio.run(scenario())


# --- end to end: Kafka -> worker -> Redis ------------------------------------------------------


def test_events_land_in_the_history_and_the_live_hash_and_offsets_are_committed(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis", mongo: Mongo
) -> None:
    topic, group = "it.e2e.v1", "it-e2e"
    _create_topic(bootstrap, topic)
    events = [
        telemetry_event(robot_id="rbt-it-a", sequence=1),
        heartbeat_event(robot_id="rbt-it-a", sequence=2),
        telemetry_event(robot_id="rbt-it-b", sequence=7, temperature_c=None),
        b"not json",  # invalid: logged, skipped, offset still committed
    ]
    _produce(bootstrap, topic, events)

    worker = asyncio.run(
        _run_worker(
            bootstrap,
            redis_url,
            topic=topic,
            group=group,
            until=lambda w: _processed(w) >= len(events),
        )
    )

    assert worker.counts[Outcome.APPLIED] == 3
    assert worker.counts[Outcome.INVALID] == 1
    a = sync_redis.hgetall("live:v1:robot:rbt-it-a")
    assert a["connectivity"] == "ONLINE"
    assert (a["x_m"], a["y_m"], a["yaw_rad"]) == ("12.4", "3.75", "1.5708")
    assert a["last_sequence"] == "2"
    assert a["last_seen_at"] == "2026-12-06T11:30:00.250Z"
    b = sync_redis.hgetall("live:v1:robot:rbt-it-b")
    assert "temperature_c" not in b
    assert "connectivity" not in b
    validator = _live_validator()
    for state in (a, b):
        assert list(validator.iter_errors(state)) == []
    assert sync_redis.zscore(LAST_SEEN_KEY, "rbt-it-a") is not None
    assert sync_redis.zscore(LAST_SEEN_KEY, "rbt-it-b") is None
    assert _committed(bootstrap, group, topic) == len(events)
    # Exit criterion E1: N valid events in, N documents in telemetry.samples.
    samples = mongo.samples()
    assert sorted((d["meta"]["robot_id"], d["sequence"]) for d in samples) == [
        ("rbt-it-a", 1),
        ("rbt-it-a", 2),
        ("rbt-it-b", 7),
    ]
    assert worker.history_documents == 3
    telemetry = next(d for d in samples if d["sequence"] == 1)
    assert telemetry["meta"] == {"robot_id": "rbt-it-a", "schema_version": "1.0"}
    assert telemetry["occurred_at"] == datetime(2026, 12, 6, 11, 30, 0, 250000, tzinfo=UTC)
    # The time field is the worker's clock, not the (past) event time: the TTL keeps it (D3).
    assert datetime.now(UTC) - telemetry["ingested_at"] < timedelta(minutes=5)
    assert telemetry["x_m"] == 12.4
    heartbeat = next(d for d in samples if d["sequence"] == 2)
    assert heartbeat["event_type"] == "robot.heartbeat.received"
    assert "x_m" not in heartbeat
    assert next(d for d in samples if d["sequence"] == 7)["temperature_c"] is None


def test_an_older_sequence_replayed_later_changes_nothing(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis"
) -> None:
    topic, group = "it.replay.v1", "it-replay"
    _create_topic(bootstrap, topic)
    _produce(bootstrap, topic, [telemetry_event(robot_id="rbt-it-r", sequence=5)])
    asyncio.run(
        _run_worker(
            bootstrap, redis_url, topic=topic, group=group, until=lambda w: _processed(w) == 1
        )
    )
    before = sync_redis.hgetall("live:v1:robot:rbt-it-r")

    old_pose = {"frame_id": "map", "x_m": -1.0, "y_m": -1.0, "yaw_rad": 0.0}
    _produce(bootstrap, topic, [telemetry_event(robot_id="rbt-it-r", sequence=4, pose=old_pose)])
    worker = asyncio.run(
        _run_worker(
            bootstrap, redis_url, topic=topic, group=group, until=lambda w: _processed(w) == 1
        )
    )

    assert worker.counts == {Outcome.STALE: 1}
    assert sync_redis.hgetall("live:v1:robot:rbt-it-r") == before


def test_a_restarted_producer_updates_the_live_state_at_once_and_old_replays_are_refused(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis"
) -> None:
    """Backlog P2-09 acceptance (ADR-0018), through Kafka: a producer restart (sequence back at
    0, newer boot epoch) is applied at once; a record of the earlier boot is still refused."""
    topic, group = "it.boot-epoch.v1", "it-boot-epoch"
    robot = "rbt-it-boot"
    _create_topic(bootstrap, topic)

    def pose(x_m: float) -> dict[str, Any]:
        return {"frame_id": "map", "x_m": x_m, "y_m": 1.0, "yaw_rad": 0.0}

    first_run = [
        telemetry_event(robot_id=robot, boot_epoch=BOOT_1, sequence=n, pose=pose(float(n)))
        for n in range(40, 43)
    ]
    restarted = [
        heartbeat_event(robot_id=robot, boot_epoch=BOOT_2, sequence=0),
        telemetry_event(robot_id=robot, boot_epoch=BOOT_2, sequence=1, pose=pose(-5.0)),
    ]
    _produce(bootstrap, topic, first_run + restarted)
    worker = asyncio.run(
        _run_worker(
            bootstrap, redis_url, topic=topic, group=group, until=lambda w: _processed(w) == 5
        )
    )
    assert worker.counts == {Outcome.APPLIED: 5}  # no record of the restarted run is stale
    state = sync_redis.hgetall(f"live:v1:robot:{robot}")
    assert (state["last_boot_epoch"], state["last_sequence"], state["x_m"]) == (
        str(BOOT_2),
        "1",
        "-5.0",
    )
    assert _live_validator().is_valid(state)

    # A late redelivery from the first run: higher sequence, older boot epoch.
    _produce(
        bootstrap,
        topic,
        [telemetry_event(robot_id=robot, boot_epoch=BOOT_1, sequence=43, pose=pose(43.0))],
    )
    worker = asyncio.run(
        _run_worker(
            bootstrap, redis_url, topic=topic, group=group, until=lambda w: _processed(w) == 1
        )
    )
    assert worker.counts == {Outcome.STALE: 1}
    assert sync_redis.hgetall(f"live:v1:robot:{robot}") == state


def test_a_restarted_worker_resumes_from_the_committed_offset(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis"
) -> None:
    topic, group = "it.restart.v1", "it-restart"
    _create_topic(bootstrap, topic)
    first = [telemetry_event(robot_id="rbt-it-s", sequence=n) for n in range(1, 5)]
    _produce(bootstrap, topic, first)
    one = asyncio.run(
        _run_worker(
            bootstrap, redis_url, topic=topic, group=group, until=lambda w: _processed(w) == 4
        )
    )
    assert one.counts == {Outcome.APPLIED: 4}
    assert _committed(bootstrap, group, topic) == 4

    second = [telemetry_event(robot_id="rbt-it-s", sequence=n) for n in range(5, 7)]
    _produce(bootstrap, topic, second)
    two = asyncio.run(
        _run_worker(
            bootstrap, redis_url, topic=topic, group=group, until=lambda w: _processed(w) >= 2
        )
    )

    # Exactly the new records: nothing before the committed offset was read again.
    assert two.counts == {Outcome.APPLIED: 2}
    assert sync_redis.hget("live:v1:robot:rbt-it-s", "last_sequence") == "6"
    assert _committed(bootstrap, group, topic) == 6


def test_uncommitted_records_are_redelivered_and_dropped_as_duplicates(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis", mongo: Mongo
) -> None:
    topic, group = "it.crash.v1", "it-crash"
    _create_topic(bootstrap, topic)
    _produce(
        bootstrap, topic, [telemetry_event(robot_id="rbt-it-c", sequence=n) for n in (1, 2, 3)]
    )

    crashed = asyncio.run(
        _run_worker(
            bootstrap,
            redis_url,
            topic=topic,
            group=group,
            until=lambda w: _processed(w) == 3,
            commit_fails=True,
        )
    )
    assert crashed.counts == {Outcome.APPLIED: 3}
    assert _committed(bootstrap, group, topic) == 0
    state = sync_redis.hgetall("live:v1:robot:rbt-it-c")

    again = asyncio.run(
        _run_worker(
            bootstrap, redis_url, topic=topic, group=group, until=lambda w: _processed(w) == 3
        )
    )

    # At-least-once: the batch comes back, and dedupe (H3) drops it before any write.
    assert again.counts == {Outcome.DUPLICATE: 3}
    assert again.history_documents == 0
    assert sync_redis.hgetall("live:v1:robot:rbt-it-c") == state
    assert len(mongo.samples()) == 3
    assert _committed(bootstrap, group, topic) == 3


def _seek_group_to_start(bootstrap: str, group: str, topic: str) -> None:
    """Commit offset 0 on every partition for a group with no active member: its next member
    reads the topic again from the start (the "seek back" of the H3 acceptance)."""
    consumer = Consumer({"bootstrap.servers": bootstrap, "group.id": group})
    try:
        consumer.commit(
            offsets=[TopicPartition(topic, p, 0) for p in range(PARTITIONS)], asynchronous=False
        )
    finally:
        consumer.close()


def test_replaying_the_same_records_twice_writes_nothing_and_counts_duplicates(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis", mongo: Mongo
) -> None:
    """Phase 2 step H3 acceptance: replay the same records (seek the group back to 0) -> no new
    document, no live change, duplicate counter = number of records, and the marks have a TTL."""
    topic, group = "it.dedupe-replay.v1", "it-dedupe-replay"
    _create_topic(bootstrap, topic)
    robots = ["rbt-it-d1", "rbt-it-d2", "rbt-it-d3"]
    events = [telemetry_event(robot_id=robots[n % 3], sequence=n) for n in range(1, 31)] + [
        heartbeat_event(robot_id=robots[0], sequence=100)
    ]
    _produce(bootstrap, topic, events)
    first = asyncio.run(
        _run_worker(
            bootstrap, redis_url, topic=topic, group=group, until=lambda w: _processed(w) == 31
        )
    )
    assert first.counts == {Outcome.APPLIED: 31}
    documents_before = len(mongo.samples())
    assert documents_before == 31
    live_before = {robot: sync_redis.hgetall(f"live:v1:robot:{robot}") for robot in robots}
    seen_before = sync_redis.zrange(LAST_SEEN_KEY, 0, -1, withscores=True)

    _seek_group_to_start(bootstrap, group, topic)
    assert _committed(bootstrap, group, topic) == 0
    replay = asyncio.run(
        _run_worker(
            bootstrap, redis_url, topic=topic, group=group, until=lambda w: _processed(w) == 31
        )
    )

    assert replay.counts == {Outcome.DUPLICATE: 31}
    assert replay.history_documents == 0
    assert len(mongo.samples()) == documents_before
    assert {r: sync_redis.hgetall(f"live:v1:robot:{r}") for r in robots} == live_before
    assert sync_redis.zrange(LAST_SEEN_KEY, 0, -1, withscores=True) == seen_before
    assert _committed(bootstrap, group, topic) == 31
    for value in events:
        event = json.loads(value)
        key = f"dedupe:v1:{event['payload']['robot_id']}:{event['event_id']}"
        assert len(sync_redis.get(key) or "") == 32  # the event's digest
        assert 0 < sync_redis.ttl(key) <= DEFAULT_DEDUPE_TTL_S


def test_copies_of_an_event_id_in_one_run_are_written_once(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis", mongo: Mongo
) -> None:
    topic, group = "it.dedupe-batch.v1", "it-dedupe-batch"
    _create_topic(bootstrap, topic)
    copied = telemetry_event(robot_id="rbt-it-copy", sequence=1)
    _produce(
        bootstrap,
        topic,
        [copied, copied, telemetry_event(robot_id="rbt-it-copy", sequence=2), copied],
    )

    worker = asyncio.run(
        _run_worker(
            bootstrap, redis_url, topic=topic, group=group, until=lambda w: _processed(w) == 4
        )
    )

    assert worker.counts == {Outcome.APPLIED: 2, Outcome.DUPLICATE: 2}
    assert sorted(d["sequence"] for d in mongo.samples()) == [1, 2]
    assert sync_redis.hget("live:v1:robot:rbt-it-copy", "last_sequence") == "2"
    assert _committed(bootstrap, group, topic) == 4


def test_a_reused_event_id_never_suppresses_another_robot_or_other_content(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis", mongo: Mongo
) -> None:
    """Security review S1: the mark is scoped to the robot and holds the event's digest."""
    topic, group = "it.dedupe-scope.v1", "it-dedupe-scope"
    _create_topic(bootstrap, topic)
    shared = {"event_id": _event_id()}
    _produce(
        bootstrap,
        topic,
        [
            telemetry_event(robot_id="rbt-it-x", sequence=1, envelope=shared),
            telemetry_event(robot_id="rbt-it-y", sequence=1, envelope=shared),  # other robot
            telemetry_event(robot_id="rbt-it-x", sequence=2, envelope=shared),  # other content
        ],
    )

    worker = asyncio.run(
        _run_worker(
            bootstrap, redis_url, topic=topic, group=group, until=lambda w: _processed(w) == 3
        )
    )

    assert worker.counts == {Outcome.APPLIED: 3}
    assert worker.id_collisions == 1
    assert sorted((d["meta"]["robot_id"], d["sequence"]) for d in mongo.samples()) == [
        ("rbt-it-x", 1),
        ("rbt-it-x", 2),
        ("rbt-it-y", 1),
    ]
    assert sync_redis.hget("live:v1:robot:rbt-it-x", "last_sequence") == "2"
    assert sync_redis.hget("live:v1:robot:rbt-it-y", "last_sequence") == "1"


def test_a_wrong_type_dedupe_key_sends_the_record_to_the_dlq(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis"
) -> None:
    topic, group = "it.dedupe-wrongtype.v1", "it-dedupe-wrongtype"
    _create_topic(bootstrap, topic)
    event_id = _event_id()
    sync_redis.hset(f"dedupe:v1:rbt-it-wt:{event_id}", mapping={"not": "a string"})
    value = telemetry_event(robot_id="rbt-it-wt", sequence=1, envelope={"event_id": event_id})
    _produce(bootstrap, topic, [value])

    worker = asyncio.run(
        _run_worker(
            bootstrap,
            redis_url,
            topic=topic,
            group=group,
            until=lambda w: w.counts[Outcome.REJECTED] == 1,
        )
    )

    # Not skipped as a "duplicate" (EXISTS would have): refused by the script before any write,
    # dead-lettered, and committed (the worker carries on).
    assert worker.dead_letters == 1
    assert sync_redis.exists("live:v1:robot:rbt-it-wt") == 0
    assert sync_redis.type(f"dedupe:v1:rbt-it-wt:{event_id}") == "hash"
    [dead] = _read_dlq(bootstrap, f"{topic}.dlq", 1)
    assert dead.value == value
    assert dead.headers["error.class"] == b"live_write_rejected"
    assert dead.headers["error.message"] == b"live-state store rejected the write: WRONGTYPE"
    assert _committed(bootstrap, group, topic) == 1


def _produce_to_partitions(bootstrap: str, topic: str, records: list[tuple[int, bytes]]) -> None:
    producer = Producer({"bootstrap.servers": bootstrap, "acks": "all", "enable.idempotence": True})
    for partition, value in records:
        producer.produce(topic, value, json.loads(value)["aggregate_id"], partition=partition)
    assert producer.flush(30) == 0


def test_a_member_joining_mid_stream_rebalances_without_deadlock_or_redelivery(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis"
) -> None:
    """Two members of one group in one event loop (two AIOConsumers): the second joins while the
    first is consuming. The first commits what it wrote in its revoke callback; nothing is lost and
    nothing is processed twice."""
    topic, group = "it.rebalance.v1", "it-rebalance"
    _create_topic(bootstrap, topic, partitions=2)

    def events(sequences: range) -> list[tuple[int, bytes]]:
        return [
            (p, telemetry_event(robot_id=f"rbt-it-rb{p}", sequence=n))
            for n in sequences
            for p in (0, 1)
        ]

    _produce_to_partitions(bootstrap, topic, events(range(1, 6)))  # 10 records

    async def scenario() -> tuple[TelemetryWorker, TelemetryWorker, int]:
        first = _RunningWorker(bootstrap, redis_url, topic=topic, group=group)
        second = _RunningWorker(bootstrap, redis_url, topic=topic, group=group)
        first.start()
        try:
            await first.wait_until(lambda: _processed(first.worker) == 10)
            second.start()
            try:
                await second.wait_until(lambda: len(second.worker.owned) == 1)
                await first.wait_until(lambda: len(first.worker.owned) == 1)
                after_rebalance = await asyncio.to_thread(_committed, bootstrap, group, topic, 2)
                await asyncio.to_thread(
                    _produce_to_partitions, bootstrap, topic, events(range(6, 11))
                )
                await second.wait_until(
                    lambda: _processed(first.worker) + _processed(second.worker) == 20
                )
            finally:
                await second.stop()
        finally:
            await first.stop()
        return first.worker, second.worker, after_rebalance

    first, second, after_rebalance = asyncio.run(asyncio.wait_for(scenario(), timeout=180))

    # The first member's revoke commit equals exactly what it had written before the rebalance.
    assert after_rebalance == 10
    # Each record processed once: no redelivery (no stale) and nothing missing.
    assert first.counts[Outcome.STALE] == second.counts[Outcome.STALE] == 0
    assert first.counts[Outcome.APPLIED] + second.counts[Outcome.APPLIED] == 20
    assert second.counts[Outcome.APPLIED] == 5
    assert _committed(bootstrap, group, topic, partitions=2) == 20
    for p in (0, 1):
        assert sync_redis.hget(f"live:v1:robot:rbt-it-rb{p}", "last_sequence") == "10"


# --- the real process: stop signal -> final commit, exit 0 -------------------------------------


def test_the_worker_process_stops_cleanly_on_a_stop_signal(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis", tmp_path: Path, mongo: Mongo
) -> None:
    """SIGTERM on Linux; CTRL_BREAK_EVENT (SIGBREAK) on Windows, which has no SIGTERM delivery."""
    _ensure_topic(bootstrap, TELEMETRY_TOPIC)
    group = "it-signal"
    health = tmp_path / "worker.health"
    _ensure_dlq_topic(bootstrap)
    env = {
        **os.environ,
        "KAFKA_BOOTSTRAP_SERVERS": bootstrap,
        "REDIS_URL": redis_url,
        "REDIS_PASSWORD": REDIS_PASSWORD,
        "TELEMETRY_GROUP_ID": group,
        "TELEMETRY_DLQ_TOPIC": DEFAULT_DLQ_TOPIC,
        "WORKER_HEALTH_FILE": str(health),
        "TELEMETRY_COMMIT_EVERY_RECORDS": "10000",
        "TELEMETRY_COMMIT_INTERVAL_MS": "60000",
        "TELEMETRY_MONGO_URL": mongo.url,
        "TELEMETRY_MONGO_WRITER_PASSWORD": WRITER_PASSWORD,
    }
    windows = sys.platform == "win32"
    log_path = tmp_path / "worker.log"
    # Windows-only constants, read with getattr so mypy on Linux (CI) accepts the module.
    new_group: int = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    # sys.executable -m, not `uv run`: the signal must reach the worker, not a launcher. Logs go to
    # a file: an unread stderr pipe could fill up and block the worker.
    with log_path.open("w", encoding="utf-8") as log_file:
        process = subprocess.Popen(
            [sys.executable, "-m", "robofleet_telemetry_worker"],
            env=env,
            stderr=log_file,
            creationflags=new_group if windows else 0,
        )
    try:
        _wait_for(health.exists, "health file", process, log_path)
        _produce(bootstrap, TELEMETRY_TOPIC, [telemetry_event(robot_id="rbt-it-sig", sequence=1)])
        _wait_for(
            lambda: sync_redis.hget("live:v1:robot:rbt-it-sig", "last_sequence") == "1",
            "live hash",
            process,
            log_path,
        )
        if windows:
            os.kill(process.pid, getattr(signal, "CTRL_BREAK_EVENT"))  # noqa: B009
        else:
            process.send_signal(signal.SIGTERM)
        process.wait(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    stderr = log_path.read_text(encoding="utf-8")

    assert process.returncode == 0, stderr[-2000:]
    logs = [json.loads(line) for line in stderr.splitlines() if line.startswith("{")]
    stopped = [entry for entry in logs if entry["msg"] == "worker stopped"]
    assert stopped
    assert stopped[0]["records_applied"] == 1
    assert stopped[0]["history_documents"] == 1
    assert all(entry["correlation_id"] for entry in logs)
    assert not health.exists()
    # The shutdown commit happened (the batch thresholds were never reached).
    assert _committed(bootstrap, group, TELEMETRY_TOPIC) == 1


def _wait_for(
    condition: Callable[[], bool],
    what: str,
    process: "subprocess.Popen[bytes]",
    log_path: Path,
    timeout_s: float = 60,
) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        if process.poll() is not None:
            logs = log_path.read_text(encoding="utf-8")[-2000:]
            pytest.fail(f"worker exited early ({process.returncode}): {logs}")
        if time.monotonic() > deadline:
            pytest.fail(f"timed out waiting for the {what}")
        time.sleep(0.2)


def _event_id() -> str:
    return str(uuid.uuid4())


def _read_up_to(bootstrap: str, topic: str, ends: dict[int, int]) -> list[tuple[int, int, bytes]]:
    """(partition, offset, value) of every record below `ends[partition]` (the committed offset)."""
    consumer = Consumer(
        {"bootstrap.servers": bootstrap, "group.id": f"it-reader-{uuid.uuid4().hex[:8]}"}
    )
    wanted = {p: end for p, end in ends.items() if end > 0}
    found: list[tuple[int, int, bytes]] = []
    try:
        consumer.assign([TopicPartition(topic, p, 0) for p in wanted])
        deadline = time.monotonic() + 60
        positions = dict.fromkeys(wanted, 0)
        while any(positions[p] < end for p, end in wanted.items()):
            if time.monotonic() > deadline:
                pytest.fail(f"could not read back the committed records: {positions} / {wanted}")
            message = consumer.poll(1.0)
            if message is None or message.error() is not None:
                continue
            partition, offset = message.partition(), message.offset()
            if partition is None or offset is None:
                continue
            positions[partition] = offset + 1
            if offset < wanted[partition]:
                found.append((partition, offset, message.value() or b""))
    finally:
        consumer.close()
    return found


def _committed_by_partition(bootstrap: str, group: str, topic: str) -> dict[int, int]:
    consumer = Consumer({"bootstrap.servers": bootstrap, "group.id": group})
    try:
        offsets = consumer.committed(
            [TopicPartition(topic, p) for p in range(PARTITIONS)], timeout=10
        )
    finally:
        consumer.close()
    return {tp.partition: max(tp.offset, 0) for tp in offsets}


# --- MongoDB outage and stop signal: the commit invariant against the real stores --------------


def test_a_mongo_outage_is_retried_nothing_is_committed_past_it_and_no_document_is_missing(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis", mongo: Mongo
) -> None:
    """Exit criterion E4 for MongoDB: stop the container mid-run, then start it again."""
    topic, group = "it.mongo-outage.v1", "it-mongo-outage"
    _create_topic(bootstrap, topic)
    robot = "rbt-it-mongo"
    first = [
        telemetry_event(robot_id=robot, sequence=n, envelope={"event_id": _event_id()})
        for n in range(1, 11)
    ]
    second = [
        telemetry_event(robot_id=robot, sequence=n, envelope={"event_id": _event_id()})
        for n in range(11, 31)
    ]
    _produce(bootstrap, topic, first)
    # Commit after every record, so "nothing committed past the failure" is visible while it lasts.
    # A long retry budget (40 attempts, about 4 minutes) so the restart lands inside it.
    options = WorkerOptions(
        commit_every_records=1,
        commit_interval_s=0.1,
        retry_initial_delay_s=0.2,
        retry_max_delay_s=1.0,
        retry_max_attempts=40,
    )
    wrapped = mongo.container.get_wrapped_container()

    async def scenario() -> tuple[TelemetryWorker, int, int]:
        running = _RunningWorker(bootstrap, redis_url, topic=topic, group=group, options=options)
        running.start()
        try:
            await running.wait_until(lambda: _processed(running.worker) == 10)
            await asyncio.sleep(0.5)  # the commit cadence (0.1 s) has run
            await asyncio.to_thread(wrapped.stop, timeout=10)
            await asyncio.to_thread(_produce, bootstrap, topic, second)
            await asyncio.sleep(10)  # the worker fetched the batch and keeps retrying its insert
            processed_during = _processed(running.worker)
            committed_during = await asyncio.to_thread(_committed, bootstrap, group, topic)
            await asyncio.to_thread(wrapped.start)
            await asyncio.to_thread(mongo.wait_until_up)
            await running.wait_until(lambda: _processed(running.worker) == 30, timeout_s=180)
        finally:
            await running.stop()
        return running.worker, processed_during, committed_during

    worker, processed_during, committed_during = asyncio.run(
        asyncio.wait_for(scenario(), timeout=360)
    )

    # During the outage: no live write without its document, no commit past the failure.
    assert processed_during == 10
    assert committed_during == 10
    # After the restart: every record committed, every event in the history (duplicates allowed,
    # never a gap), and the live state at the last sequence.
    assert worker.counts == {Outcome.APPLIED: 30}
    assert worker.dead_letters == 0  # exit criterion E4: an outage never reaches the DLQ (D4)
    assert _committed(bootstrap, group, topic) == 30
    stored = [d["event_id"] for d in mongo.samples() if d["meta"]["robot_id"] == robot]
    expected = {json.loads(value)["event_id"] for value in first + second}
    assert set(stored) == expected
    assert len(stored) >= 30
    assert sync_redis.hget(f"live:v1:robot:{robot}", "last_sequence") == "30"


def _start_worker_process(
    env: dict[str, str], log_path: Path, *, python_args: tuple[str, ...] = ()
) -> "subprocess.Popen[bytes]":
    new_group: int = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    with log_path.open("w", encoding="utf-8") as log_file:
        return subprocess.Popen(  # noqa: S603 (this interpreter, constants of this module)
            [sys.executable, *(python_args or ("-m", "robofleet_telemetry_worker"))],
            env=env,
            stderr=log_file,
            creationflags=new_group if sys.platform == "win32" else 0,
        )


def _send_stop(process: "subprocess.Popen[bytes]") -> None:
    if sys.platform == "win32":
        os.kill(process.pid, getattr(signal, "CTRL_BREAK_EVENT"))  # noqa: B009
    else:
        process.send_signal(signal.SIGTERM)


def test_a_stop_signal_mid_stream_commits_no_offset_without_its_document(
    bootstrap: str, redis_url: str, mongo: Mongo, tmp_path: Path
) -> None:
    """SIGTERM (CTRL_BREAK_EVENT on Windows) while the worker works through a backlog of 3,000
    records in batches of 500: exit 0, and every record below each committed offset has its
    document in telemetry.samples."""
    # The process reads the real topic name (TELEMETRY_TOPIC); its own group keeps it apart from the
    # other test that uses that topic.
    topic, group = TELEMETRY_TOPIC, "it-signal-mid"
    _ensure_topic(bootstrap, topic)
    robots = [f"rbt-it-mid{n}" for n in range(6)]
    events = [
        telemetry_event(robot_id=robots[n % 6], sequence=n, envelope={"event_id": _event_id()})
        for n in range(3000)
    ]
    _produce(bootstrap, topic, events)
    health = tmp_path / "worker.health"
    log_path = tmp_path / "worker.log"
    _ensure_dlq_topic(bootstrap)
    env = {
        **os.environ,
        "KAFKA_BOOTSTRAP_SERVERS": bootstrap,
        "REDIS_URL": redis_url,
        "REDIS_PASSWORD": REDIS_PASSWORD,
        "TELEMETRY_GROUP_ID": group,
        "TELEMETRY_DLQ_TOPIC": DEFAULT_DLQ_TOPIC,
        "WORKER_HEALTH_FILE": str(health),
        "TELEMETRY_COMMIT_EVERY_RECORDS": "100",
        "TELEMETRY_COMMIT_INTERVAL_MS": "1000",
        "TELEMETRY_BATCH_MAX_RECORDS": "500",
        "TELEMETRY_BATCH_MAX_WAIT_MS": "200",
        "TELEMETRY_MONGO_URL": mongo.url,
        "TELEMETRY_MONGO_WRITER_PASSWORD": WRITER_PASSWORD,
    }
    process = _start_worker_process(env, log_path)
    try:
        _wait_for(lambda: len(mongo.samples()) > 0, "first documents", process, log_path)
        _send_stop(process)
        process.wait(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    stderr = log_path.read_text(encoding="utf-8")
    assert process.returncode == 0, stderr[-2000:]

    committed = _committed_by_partition(bootstrap, group, topic)
    assert sum(committed.values()) > 0, "nothing was committed: the test proves nothing"
    # The stop came while the backlog was still being consumed, not after it.
    assert sum(committed.values()) < len(events), "the whole backlog was done: not mid-stream"
    stored = {d["event_id"] for d in mongo.samples()}
    below = _read_up_to(bootstrap, topic, committed)
    assert len(below) == sum(committed.values())
    missing = [(p, o) for p, o, value in below if json.loads(value)["event_id"] not in stored]
    assert missing == []


# --- Kafka stops answering ---------------------------------------------------------------------

# The real entry point, with 5 s instead of 60 s for one Kafka call.
SHORT_DEADLINE = (
    "-c",
    "from robofleet_telemetry_worker import __main__ as entry;"
    " entry.CALL_DEADLINE_S = 5.0;"
    " raise SystemExit(entry.main())",
)


_BROKER_NOT_READY = (
    KafkaError.NOT_COORDINATOR,
    KafkaError.COORDINATOR_NOT_AVAILABLE,
    KafkaError.COORDINATOR_LOAD_IN_PROGRESS,
    KafkaError._WAIT_COORD,
    KafkaError.NOT_LEADER_FOR_PARTITION,
    KafkaError.LEADER_NOT_AVAILABLE,
)


def _once_broker_ready[T](call: Callable[[], T], timeout_s: float = 30) -> T:
    """A broker that just started, or was just unpaused, may not coordinate the group or lead the
    partitions of a new topic yet."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            return call()
        except KafkaException as error:
            if error.args[0].code() not in _BROKER_NOT_READY or time.monotonic() > deadline:
                raise
        time.sleep(0.5)


def _end_offsets(bootstrap: str, topic: str) -> list[TopicPartition]:
    consumer = Consumer({"bootstrap.servers": bootstrap, "group.id": "it-end-offsets"})

    def end_offsets() -> list[TopicPartition]:
        partitions = [TopicPartition(topic, p) for p in range(PARTITIONS)]
        ends = [consumer.get_watermark_offsets(tp, timeout=10)[1] for tp in partitions]
        return [TopicPartition(topic, p, end) for p, end in enumerate(ends)]

    try:
        return _once_broker_ready(end_offsets)
    finally:
        consumer.close()


def _end(bootstrap: str, topic: str) -> int:
    return sum(tp.offset for tp in _end_offsets(bootstrap, topic))


def _seek_group_to_end(bootstrap: str, group: str, topic: str) -> None:
    """Skip the thousands of records other tests left in a shared topic."""
    consumer = Consumer({"bootstrap.servers": bootstrap, "group.id": group})
    try:
        end = _end_offsets(bootstrap, topic)
        _once_broker_ready(lambda: consumer.commit(offsets=end, asynchronous=False))
    finally:
        consumer.close()


def test_a_commit_stuck_on_a_silent_kafka_ends_the_process_and_a_new_one_resumes(
    kafka: Kafka, redis_url: str, sync_redis: "redis.Redis", mongo: Mongo, tmp_path: Path
) -> None:
    """Needs a real process: what kept the frozen worker alive is the library's thread, which the
    interpreter waits for at exit. An in-process test would not see it."""
    bootstrap, topic, group, robot = kafka.address, TELEMETRY_TOPIC, "it-stuck", "rbt-it-stuck"
    _ensure_topic(bootstrap, topic)
    _ensure_dlq_topic(bootstrap)
    env = {
        **os.environ,
        "KAFKA_BOOTSTRAP_SERVERS": bootstrap,
        "REDIS_URL": redis_url,
        "REDIS_PASSWORD": REDIS_PASSWORD,
        "TELEMETRY_GROUP_ID": group,
        "TELEMETRY_DLQ_TOPIC": DEFAULT_DLQ_TOPIC,
        "WORKER_HEALTH_FILE": str(tmp_path / "worker.health"),
        "TELEMETRY_COMMIT_EVERY_RECORDS": "10000",
        "TELEMETRY_COMMIT_INTERVAL_MS": "20000",
        "TELEMETRY_MONGO_URL": mongo.url,
        "TELEMETRY_MONGO_WRITER_PASSWORD": WRITER_PASSWORD,
    }

    def send(sequence: int) -> None:
        _produce(bootstrap, topic, [telemetry_event(robot_id=robot, sequence=sequence)])

    def applied(sequence: int) -> bool:
        return sync_redis.hget(f"live:v1:robot:{robot}", "last_sequence") == str(sequence)

    _seek_group_to_end(bootstrap, group, topic)
    first_log, second_log = tmp_path / "first.log", tmp_path / "second.log"
    first = _start_worker_process(env, first_log, python_args=SHORT_DEADLINE)
    try:
        send(1)
        _wait_for(lambda: applied(1), "first record", first, first_log)
        everything = _end(bootstrap, topic)
        _wait_for(
            lambda: _committed(bootstrap, group, topic) == everything, "commit", first, first_log
        )
        send(2)  # just after a commit: applied at once, its own commit is due 20 s later
        _wait_for(lambda: applied(2), "second record", first, first_log)
        with kafka.paused():
            first.wait(timeout=60)
    finally:
        if first.poll() is None:
            first.kill()
            first.wait()
    first_logs = first_log.read_text(encoding="utf-8")
    assert first.returncode == 1, first_logs[-2000:]
    assert "commit() did not return within 5 s" in first_logs

    resumed_from = _once_broker_ready(lambda: _committed(bootstrap, group, topic))
    assert resumed_from >= everything
    send(3)
    second = _start_worker_process(env, second_log)
    try:
        # The dead process never left the group: its session (45 s) has to expire first.
        _wait_for(lambda: applied(3), "third record", second, second_log, timeout_s=120)
        _send_stop(second)
        second.wait(timeout=30)
    finally:
        if second.poll() is None:
            second.kill()
            second.wait()
    second_logs = second_log.read_text(encoding="utf-8")
    assert second.returncode == 0, second_logs[-2000:]

    end = _end(bootstrap, topic)
    assert _committed(bootstrap, group, topic) == end
    stopped = next(json.loads(x) for x in second_logs.splitlines() if "worker stopped" in x)
    handled = sum(stopped[f"records_{outcome.value}"] for outcome in Outcome)
    assert handled == end - resumed_from
    stored = {d["sequence"] for d in mongo.samples() if d["meta"]["robot_id"] == robot}
    assert stored == {1, 2, 3}


def test_an_idle_consumer_outlives_a_real_kafka_outage(kafka: Kafka) -> None:
    """The idle probe against a real broker: quiet topic, then a broker that does not answer (not
    even another client) for longer than the deadline, then a record."""
    topic = "it.idle-outage.v1"
    _create_topic(kafka.address, topic)
    config = consumer_config(kafka.address, "it-idle-outage", "it-idle")
    assert kafka_answers(config, topic)

    async def ignore_assign(_partitions: list[tuple[str, int]]) -> None: ...

    async def ignore_revoke(_partitions: list[tuple[str, int]], _lost: bool) -> None: ...

    async def scenario() -> int:
        consumer = KafkaTelemetryConsumer(
            config, topic=topic, poll_timeout_s=0.2, call_deadline_s=12.0, idle_probe_after_s=0.5
        )
        await consumer.start(ignore_assign, ignore_revoke)
        try:
            quiet_until = time.monotonic() + 20
            while time.monotonic() < quiet_until:
                assert await consumer.poll_batch() == []
            with kafka.paused():
                assert not await asyncio.to_thread(kafka_answers, config, topic)
                outage_until = time.monotonic() + 30
                while time.monotonic() < outage_until:
                    assert await consumer.poll_batch() == []
                    assert not await consumer.caught_up()
            await asyncio.to_thread(_produce, kafka.address, topic, [telemetry_event()])
            back_until = time.monotonic() + 90
            records = 0
            while not records and time.monotonic() < back_until:
                records = len(await consumer.poll_batch())
            return records
        finally:
            await consumer.close()

    assert asyncio.run(asyncio.wait_for(scenario(), timeout=240)) == 1


def test_a_wrong_writer_password_exits_1_without_printing_it(
    bootstrap: str, redis_url: str, mongo: Mongo, tmp_path: Path
) -> None:
    wrong = "test-only-wrong-writer-password"
    log_path = tmp_path / "worker.log"
    env = {
        **os.environ,
        "KAFKA_BOOTSTRAP_SERVERS": bootstrap,
        "REDIS_URL": redis_url,
        "REDIS_PASSWORD": REDIS_PASSWORD,
        "TELEMETRY_GROUP_ID": "it-wrong-password",
        "WORKER_HEALTH_FILE": str(tmp_path / "worker.health"),
        "TELEMETRY_MONGO_URL": mongo.url,
        "TELEMETRY_MONGO_WRITER_PASSWORD": wrong,
    }
    process = _start_worker_process(env, log_path)
    try:
        process.wait(timeout=60)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    stderr = log_path.read_text(encoding="utf-8")

    assert process.returncode == 1, stderr[-2000:]
    assert "MongoDB refused the writer" in stderr
    assert wrong not in stderr
    assert WRITER_PASSWORD not in stderr


def test_a_real_partial_bulk_failure_reports_only_the_bad_document(mongo: Mongo) -> None:
    """The partial-failure behaviour of insert_many(ordered=False) on the real time-series
    collection (phase-2-plan.md §6, "to verify"): a document without the time field fails alone,
    by its index, non-retryable; the others are stored."""
    now = datetime.now(UTC)

    def document(sequence: int) -> Document:
        return {
            "ingested_at": now,
            "occurred_at": now,
            "event_id": _event_id(),
            "event_type": "robot.heartbeat.received",
            "meta": {"robot_id": "rbt-it-partial", "schema_version": "1.0"},
            "sequence": sequence,
            "boot_epoch": 0,
        }

    bad = document(2)
    del bad["ingested_at"]  # a time-series collection refuses a document without its time field

    async def scenario() -> tuple[DocumentFailure, ...]:
        store = MongoHistoryStore(create_mongo_client(mongo.url, WRITER_PASSWORD))
        try:
            return await store.insert([document(1), bad, document(3)])
        finally:
            await store.close()

    failures = asyncio.run(scenario())

    assert len(failures) == 1
    assert failures[0].index == 1
    # The server's code for it must be in the permanent allowlist (2 BadValue), or the inverted
    # classification would retry it, then exit 1, instead of sending its record to the DLQ.
    assert failures[0].code == 2, failures[0].code  # measured on mongo:8.0.40: BadValue
    assert failures[0].code in PERMANENT_DOCUMENT_CODES
    assert failures[0].retryable is False
    stored = sorted(
        d["sequence"] for d in mongo.samples() if d["meta"]["robot_id"] == "rbt-it-partial"
    )
    assert stored == [1, 3]


# --- Phase 2 step H4: the DLQ against the real broker ------------------------------------------


@dataclass
class DeadRecord:
    key: bytes | None
    value: bytes | None
    headers: dict[str, bytes | None]
    header_list: list[tuple[str, bytes | None]]


def _read_dlq(bootstrap: str, topic: str, expected: int, timeout_s: float = 60) -> list[DeadRecord]:
    """The first `expected` records of a one-partition DLQ topic, in order."""
    consumer = Consumer(
        {"bootstrap.servers": bootstrap, "group.id": f"it-dlq-reader-{uuid.uuid4().hex[:8]}"}
    )
    found: list[DeadRecord] = []
    try:
        consumer.assign([TopicPartition(topic, 0, 0)])
        deadline = time.monotonic() + timeout_s
        while len(found) < expected:
            if time.monotonic() > deadline:
                pytest.fail(f"only {len(found)} of {expected} DLQ records found in {topic}")
            message = consumer.poll(1.0)
            if message is None or message.error() is not None:
                continue
            raw = message.headers() or []
            items = list(raw.items()) if isinstance(raw, dict) else raw
            pairs = [
                (str(name), value if not isinstance(value, str) else value.encode())
                for name, value in items
            ]
            found.append(DeadRecord(message.key(), message.value(), dict(pairs), pairs))
    finally:
        consumer.close()
    return found


RawHeaders = list[tuple[str, str | bytes | None]]
RawRecord = tuple[bytes, bytes, RawHeaders]


def _produce_raw(bootstrap: str, topic: str, records: list[RawRecord]) -> None:
    """(key, value, headers) to partition 0, in order."""
    producer = Producer({"bootstrap.servers": bootstrap, "acks": "all", "enable.idempotence": True})
    for key, value, headers in records:
        producer.produce(topic, value, key, partition=0, headers=headers)
    assert producer.flush(30) == 0


_HANDLED_TYPES = ("robot.telemetry.received", "robot.heartbeat.received")
# The invalid contract fixtures of the two event types the worker handles. The others
# (robot.disconnected--unknown-reason) have an event type the worker does not handle: IGNORED, not
# dead-lettered, as before (the topic may carry future event types).
_DLQ_FIXTURES = sorted(
    path
    for path in (EXAMPLES / "invalid").glob("robot.*.json")
    if path.name.startswith(_HANDLED_TYPES)
)


def test_each_invalid_fixture_lands_in_the_dlq_byte_for_byte_and_the_next_record_is_applied(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis", mongo: Mongo
) -> None:
    """Acceptance of H4: each invalid fixture, sent between two valid records on one partition,
    lands in the DLQ with every header and its exact original bytes, and the valid record after it
    is applied and committed."""
    assert len(_DLQ_FIXTURES) == 15
    topic, group = "it.dlq-fixtures.v1", "it-dlq-fixtures"
    _create_topic(bootstrap, topic, partitions=1)
    robot = "rbt-it-dlq"
    records: list[RawRecord] = []
    fixture_offsets: list[int] = []
    sequence = 0

    def valid() -> RawRecord:
        nonlocal sequence
        sequence += 1
        return (robot.encode(), telemetry_event(robot_id=robot, sequence=sequence), [])

    records.append(valid())
    for path in _DLQ_FIXTURES:
        fixture_offsets.append(len(records))
        records.append((b"rbt-wh1-003", path.read_bytes(), [("source", path.name.encode())]))
        records.append(valid())
    _produce_raw(bootstrap, topic, records)

    worker = asyncio.run(
        _run_worker(
            bootstrap,
            redis_url,
            topic=topic,
            group=group,
            until=lambda w: _processed(w) >= len(records),
        )
    )

    assert worker.counts == {Outcome.APPLIED: sequence, Outcome.INVALID: len(_DLQ_FIXTURES)}
    assert worker.dead_letters == len(_DLQ_FIXTURES)
    dead = _read_dlq(bootstrap, f"{topic}.dlq", len(_DLQ_FIXTURES))
    for item, path, offset in zip(dead, _DLQ_FIXTURES, fixture_offsets, strict=True):
        assert item.value == path.read_bytes(), path.name  # the original bytes, unchanged
        assert item.key == b"rbt-wh1-003"
        assert item.header_list[0] == ("source", path.name.encode())  # original headers kept
        assert [name for name, _ in item.header_list[1:]] == list(DLQ_HEADERS)
        assert item.headers["error.class"] == b"invalid_record"
        message = item.headers["error.message"]
        assert message
        assert b"rbt-wh1-003" not in message
        assert item.headers["original.topic"] == topic.encode()
        assert item.headers["original.partition"] == b"0"
        assert item.headers["original.offset"] == str(offset).encode()
        failed_at = item.headers["failed_at"] or b""
        assert datetime.now(UTC) - datetime.fromisoformat(failed_at.decode()) < timedelta(minutes=5)
        assert item.headers["consumer.group"] == group.encode()
    # Every valid record after a dead letter was applied, stored and committed.
    assert sync_redis.hget(f"live:v1:robot:{robot}", "last_sequence") == str(sequence)
    assert len([d for d in mongo.samples() if d["meta"]["robot_id"] == robot]) == sequence
    assert _committed(bootstrap, group, topic, partitions=1) == len(records)


def test_a_wrong_type_robot_key_gives_a_dlq_record_not_a_halt(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis"
) -> None:
    topic, group = "it.dlq-wrongtype.v1", "it-dlq-wrongtype"
    _create_topic(bootstrap, topic, partitions=1)
    sync_redis.set("live:v1:robot:rbt-it-broken", "not a hash")
    broken = telemetry_event(robot_id="rbt-it-broken", sequence=1)
    _produce_raw(
        bootstrap,
        topic,
        [
            (b"rbt-it-fine", telemetry_event(robot_id="rbt-it-fine", sequence=1), []),
            (b"rbt-it-broken", broken, [("trace", b"t-9")]),
            (b"rbt-it-fine", telemetry_event(robot_id="rbt-it-fine", sequence=2), []),
        ],
    )

    worker = asyncio.run(
        _run_worker(
            bootstrap, redis_url, topic=topic, group=group, until=lambda w: _processed(w) >= 3
        )
    )

    assert worker.counts == {Outcome.APPLIED: 2, Outcome.REJECTED: 1}
    [dead] = _read_dlq(bootstrap, f"{topic}.dlq", 1)
    assert (dead.key, dead.value) == (b"rbt-it-broken", broken)
    assert dead.headers["trace"] == b"t-9"
    assert dead.headers["error.class"] == b"live_write_rejected"
    # The error code only: the server's reply names the key and is only logged.
    assert dead.headers["error.message"] == b"live-state store rejected the write: WRONGTYPE"
    assert dead.headers["original.offset"] == b"1"
    assert sync_redis.get("live:v1:robot:rbt-it-broken") == "not a hash"  # untouched
    assert sync_redis.hget("live:v1:robot:rbt-it-fine", "last_sequence") == "2"
    assert _committed(bootstrap, group, topic, partitions=1) == 3


def test_a_compressed_record_too_large_for_the_dlq_goes_as_a_stub_not_a_halt(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis"
) -> None:
    """Security review S2 of H4: a gzip record of a few KB on the wire decompresses to 3 MB, over
    what the DLQ takes. It must go as a stub (no value, its size in a header) and the worker must
    go on, not retry it until it halts on every restart."""
    topic, group = "it.dlq-oversize.v1", "it-dlq-oversize"
    _create_topic(bootstrap, topic, partitions=1)
    huge = b"{" + b" " * 3_000_000 + b"}"
    producer = Producer(
        {
            "bootstrap.servers": bootstrap,
            "acks": "all",
            "compression.type": "gzip",
            "message.max.bytes": 4_000_000,  # the client's check is on the uncompressed size
        }
    )
    producer.produce(topic, huge, b"rbt-it-big", partition=0, headers=[("trace", b"t-1")])
    after = telemetry_event(robot_id="rbt-it-big", sequence=1)
    producer.produce(topic, after, b"rbt-it-big", partition=0)
    assert producer.flush(30) == 0

    worker = asyncio.run(
        _run_worker(
            bootstrap, redis_url, topic=topic, group=group, until=lambda w: _processed(w) >= 2
        )
    )

    assert worker.counts == {Outcome.INVALID: 1, Outcome.APPLIED: 1}
    [dead] = _read_dlq(bootstrap, f"{topic}.dlq", 1)
    assert dead.value is None
    assert dead.key == b"rbt-it-big"
    assert "trace" not in dead.headers
    assert dead.headers["original.truncated"] == b"true"
    assert dead.headers["original.value.bytes"] == str(len(huge)).encode()
    assert dead.headers["error.class"] == b"invalid_record"
    message = dead.headers["error.message"] or b""
    assert message.endswith(b"[original too large for the DLQ: stub]")
    assert sync_redis.hget("live:v1:robot:rbt-it-big", "last_sequence") == "1"
    assert _committed(bootstrap, group, topic, partitions=1) == 2


def test_a_dlq_produce_failure_halts_without_committing_the_poisoned_offset(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis"
) -> None:
    """Deterministic DLQ failure: the DLQ topic does not exist and auto-creation is off, so every
    delivery report is an error after the (short) delivery timeout. The worker retries, then halts
    (WorkerFatalError, exit 1) without committing the poisoned offset or anything after it."""
    topic, group = "it.dlq-down.v1", "it-dlq-down"
    _create_topic(bootstrap, topic, partitions=1)
    options = WorkerOptions(
        commit_every_records=1,
        commit_interval_s=0.1,
        retry_initial_delay_s=0.1,
        retry_max_delay_s=0.2,
        retry_max_attempts=2,
    )
    _produce_raw(
        bootstrap,
        topic,
        [(b"rbt-it-down", telemetry_event(robot_id="rbt-it-down", sequence=1), [])],
    )

    async def scenario() -> int:
        running = _RunningWorker(
            bootstrap,
            redis_url,
            topic=topic,
            group=group,
            options=options,
            dlq_topic="it.dlq-missing.v1",
            create_dlq_topic=False,
            dlq_delivery_timeout_ms=1_000,
        )
        running.start()
        try:
            await running.wait_until(lambda: _processed(running.worker) == 1)
            await asyncio.sleep(0.5)  # the commit cadence (0.1 s) has run
            committed_before = await asyncio.to_thread(_committed, bootstrap, group, topic, 1)
            await asyncio.to_thread(
                _produce_raw,
                bootstrap,
                topic,
                [
                    (b"rbt-it-down", b"not json at all", []),
                    (b"rbt-it-down", telemetry_event(robot_id="rbt-it-down", sequence=2), []),
                ],
            )
            assert running.task is not None
            with pytest.raises(WorkerFatalError, match="DLQ unavailable after 2 attempts"):
                await asyncio.wait_for(asyncio.shield(running.task), timeout=60)
        finally:
            await running.stop_after_failure()
        return committed_before

    committed_before = asyncio.run(asyncio.wait_for(scenario(), timeout=120))

    assert committed_before == 1
    # Nothing at or past the poisoned offset (1) was committed, and the record after it was not
    # applied: the restarted worker resumes at the poisoned record.
    assert _committed(bootstrap, group, topic, partitions=1) == 1
    assert sync_redis.hget("live:v1:robot:rbt-it-down", "last_sequence") == "1"


def test_the_worker_keeps_going_after_1000_poison_records(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis"
) -> None:
    topic, group = "it.dlq-many.v1", "it-dlq-many"
    _create_topic(bootstrap, topic, partitions=1)
    poison: list[RawRecord] = [(b"rbt-it-many", f"garbage {n}".encode(), []) for n in range(1000)]
    tail: list[RawRecord] = [
        (b"rbt-it-many", telemetry_event(robot_id="rbt-it-many", sequence=1), [])
    ]
    _produce_raw(bootstrap, topic, poison + tail)

    started = time.monotonic()
    worker = asyncio.run(
        _run_worker(
            bootstrap, redis_url, topic=topic, group=group, until=lambda w: _processed(w) >= 1001
        )
    )
    elapsed = time.monotonic() - started

    assert worker.counts == {Outcome.INVALID: 1000, Outcome.APPLIED: 1}
    assert worker.dead_letters == 1000
    assert sync_redis.hget("live:v1:robot:rbt-it-many", "last_sequence") == "1"
    assert _committed(bootstrap, group, topic, partitions=1) == 1001
    dead = _read_dlq(bootstrap, f"{topic}.dlq", 1000)
    assert [d.value for d in dead] == [value for _key, value, _headers in poison]
    print(f"1,000 poison records dead-lettered and 1 applied in {elapsed:.1f} s (measured)")


# --- liveness monitor (Phase 2 step H5, ADR-0022) ----------------------------------------------

STALE, OFFLINE = ConnectivityState.STALE, ConnectivityState.OFFLINE
_CAS_NOW = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)


def test_silent_robots_reads_exact_integer_scores_up_to_the_bound(
    redis_url: str, sync_redis: "redis.Redis"
) -> None:
    t0 = 1_767_254_400_000
    sync_redis.zadd(LAST_SEEN_KEY, {"rbt-a": t0 + 59_000, "rbt-b": t0 + 60_000, "rbt-c": t0 + 61})

    async def scenario() -> list[tuple[str, int]]:
        store = RedisLiveStateStore(create_redis_client(redis_url, REDIS_PASSWORD))
        try:
            return await store.silent_robots(t0 + 60_000)  # the bound is inclusive
        finally:
            await store.close()

    assert asyncio.run(scenario()) == [
        ("rbt-c", t0 + 61),
        ("rbt-a", t0 + 59_000),
        ("rbt-b", t0 + 60_000),
    ]


def test_connectivity_script_moves_forward_only_and_a_fresher_heartbeat_wins(
    redis_url: str, sync_redis: "redis.Redis"
) -> None:
    online = {"connectivity": "ONLINE"}
    _apply_all(redis_url, [_update(1, robot_id="rbt-cas", set=online, score=59_000, at_ms=59_000)])

    async def scenario() -> list[ConnectivityChange]:
        store = RedisLiveStateStore(create_redis_client(redis_url, REDIS_PASSWORD))
        try:
            changes = [
                await store.set_connectivity("rbt-cas", 58_000, STALE, _CAS_NOW),  # not its score
                await store.set_connectivity("rbt-cas", 59_000, STALE, _CAS_NOW),
                await store.set_connectivity("rbt-cas", 59_000, STALE, _CAS_NOW),
                await store.set_connectivity("rbt-cas", 59_000, OFFLINE, _CAS_NOW),
                await store.set_connectivity("rbt-cas", 59_000, STALE, _CAS_NOW),  # never back
            ]
            # A heartbeat lands between the monitor's read and its compare-and-set: it wins.
            fresh = _update(2, robot_id="rbt-cas", set=online, score=60_000, at_ms=60_000)
            await store.apply(fresh, _event_id())
            changes.append(await store.set_connectivity("rbt-cas", 59_000, OFFLINE, _CAS_NOW))
            changes.append(await store.set_connectivity("rbt-nobody", 1, STALE, _CAS_NOW))
            return changes
        finally:
            await store.close()

    changes = asyncio.run(scenario())
    moved, unchanged = ConnectivityResult.MOVED, ConnectivityResult.UNCHANGED
    fresher = ConnectivityChange(ConnectivityResult.FRESHER, "")
    assert changes == [
        fresher,
        ConnectivityChange(moved, "ONLINE"),
        ConnectivityChange(unchanged, "STALE"),
        ConnectivityChange(moved, "STALE"),
        ConnectivityChange(unchanged, "OFFLINE"),
        fresher,
        fresher,
    ]
    state = sync_redis.hgetall("live:v1:robot:rbt-cas")
    assert state["connectivity"] == "ONLINE"  # the heartbeat script's job, unchanged
    assert state["updated_at"] == "2026-12-23T10:00:00.000Z"  # set by the last move
    assert sync_redis.exists("live:v1:robot:rbt-nobody") == 0


def test_connectivity_script_never_creates_a_hash_and_checks_key_types_first(
    redis_url: str, sync_redis: "redis.Redis"
) -> None:
    sync_redis.zadd(LAST_SEEN_KEY, {"rbt-orphan": 5, "rbt-wrong": 5})
    sync_redis.set("live:v1:robot:rbt-wrong", "not a hash")

    async def scenario() -> tuple[ConnectivityChange, list[str]]:
        store = RedisLiveStateStore(create_redis_client(redis_url, REDIS_PASSWORD))
        errors: list[str] = []
        try:
            orphan = await store.set_connectivity("rbt-orphan", 5, STALE, _CAS_NOW)
            calls: list[Callable[[], Any]] = [
                lambda: store.set_connectivity("rbt-wrong", 5, STALE, _CAS_NOW),
                lambda: _replace_zset_with_a_string(sync_redis),
                lambda: store.set_connectivity("rbt-orphan", 5, STALE, _CAS_NOW),
                lambda: store.silent_robots(10),
            ]
            for call in calls:
                try:
                    await call()
                except StoreRejectedError as error:
                    errors.append(error.reason)
            return orphan, errors
        finally:
            await store.close()

    orphan, errors = asyncio.run(scenario())
    assert orphan == ConnectivityChange(ConnectivityResult.NO_HASH, "")
    assert errors == ["WRONGTYPE", "WRONGTYPE", "WRONGTYPE"]
    assert sync_redis.exists("live:v1:robot:rbt-orphan") == 0  # no hash with only connectivity
    assert sync_redis.get("live:v1:robot:rbt-wrong") == "not a hash"


async def _replace_zset_with_a_string(client: "redis.Redis") -> None:
    client.delete(LAST_SEEN_KEY)
    client.set(LAST_SEEN_KEY, "not a zset")


def test_caught_up_compares_each_owned_partition_with_its_high_watermark(bootstrap: str) -> None:
    """The lag gate's measure (H5) on a real broker: behind while a backlog is read, caught up
    once every partition is read to its high watermark, and caught up again after a restart with
    nothing new (no record consumed: the committed offset stands in for the position)."""
    topic, group = "it.lag.v1", "it-lag"
    _create_topic(bootstrap, topic)
    _produce(
        bootstrap,
        topic,
        [telemetry_event(robot_id=f"rbt-lag-{n % 5}", sequence=n) for n in range(1, 61)],
    )

    async def no_revoke(_partitions: list[tuple[str, int]], _lost: bool) -> None:
        return None

    async def no_assign(_partitions: list[tuple[str, int]]) -> None:
        return None

    def new_consumer() -> KafkaTelemetryConsumer:
        return KafkaTelemetryConsumer(
            consumer_config(bootstrap, group, f"it-{uuid.uuid4().hex[:8]}"),
            topic=topic,
            batch_size=5,
            poll_timeout_s=0.5,
        )

    async def scenario() -> tuple[bool, bool, bool, bool, int]:
        consumer = new_consumer()
        await consumer.start(no_assign, no_revoke)
        nexts: dict[tuple[str, int], int] = {}
        try:
            before_any_poll = await consumer.caught_up()
            first: list[Any] = []
            for _ in range(60):
                first = await consumer.poll_batch()
                if first:
                    break
            behind = await consumer.caught_up()
            seen = list(first)
            for _ in range(200):
                if len(seen) >= 60:
                    break
                seen += await consumer.poll_batch()
            for item in seen:
                nexts[(item.topic, item.partition)] = item.offset + 1
            drained = await consumer.caught_up()
            await consumer.commit(nexts)
        finally:
            await consumer.close()

        restarted = new_consumer()
        await restarted.start(no_assign, no_revoke)
        extra = 0
        try:
            after_restart = False
            for _ in range(60):
                extra += len(await restarted.poll_batch())
                after_restart = await restarted.caught_up()
                if after_restart:
                    break
        finally:
            await restarted.close()
        return before_any_poll, behind, drained, after_restart, extra

    before_any_poll, behind, drained, after_restart, extra = asyncio.run(scenario())
    assert (before_any_poll, behind, drained, after_restart) == (False, False, True, True)
    assert extra == 0


# The simulator's own events: warehouse-1 (fixed seed), --real-time-factor 0, boot epoch set.
SCENARIO = (
    Path(__file__).resolve().parents[3] / "apps" / "simulator" / "scenarios" / "warehouse-1.yaml"
)
SIM_T0_MS = 1_767_254_400_000  # the scenario epoch, 2026-01-01T08:00:00Z, in Unix ms
SIM_ROBOTS = tuple(f"rbt-sim-amr-000{n}" for n in range(1, 6))
DROPPED = "rbt-sim-amr-0003"  # network_drop at 60 s for 30 s: last heartbeat at 59.0 s
# A long fallback: the test feeds the stream in steps and waits between them, and those waits
# must never look like silence (phase-2-plan.md E5).
PACED = LivenessSettings(stale_after_s=3, offline_after_s=10, fallback_after_s=600)
SimEvent = tuple[int, bytes]  # (occurred_at - SIM_T0_MS, record value)


def _simulate(duration_s: float, boot_epoch: int) -> list[SimEvent]:
    sink = InMemorySink()
    simulation = Simulation(
        load_scenario(SCENARIO), sink, real_time_factor=0, boot_epoch=boot_epoch
    )
    asyncio.run(simulation.run(duration_s))
    return [
        (epoch_ms(json.loads(value)["occurred_at"]) - SIM_T0_MS, value)
        for _key, value in sink.messages
    ]


def _between(events: list[SimEvent], start_s: int, end_s: int) -> list[SimEvent]:
    return [event for event in events if start_s * 1000 <= event[0] < end_s * 1000]


class _Feeder:
    """One idempotent producer, flushed in a thread so the worker's event loop keeps running."""

    def __init__(self, bootstrap: str, topic: str) -> None:
        self._topic = topic
        self._producer = Producer(
            {"bootstrap.servers": bootstrap, "acks": "all", "enable.idempotence": True}
        )

    def _send(self, events: list[SimEvent]) -> None:
        for _at, value in events:
            self._producer.produce(self._topic, value, json.loads(value)["aggregate_id"])
        assert self._producer.flush(30) == 0

    async def send(self, events: list[SimEvent]) -> None:
        await asyncio.to_thread(self._send, events)


class _LivenessRun:
    """Feeds one worker step by step. After each step it waits until the worker has processed
    every record AND a liveness round completed at the step's newest event time, then records
    each robot's stored connectivity. Event-driven waits only: no wall-clock assertion."""

    def __init__(self, running: _RunningWorker, feeder: _Feeder, client: "redis.Redis") -> None:
        self.running = running
        self._feeder = feeder
        self._redis = client
        self.produced = 0
        self.judged_at: list[int] = []  # event time (ms after SIM_T0_MS) of each snapshot
        self.timeline: dict[str, list[str]] = {robot: [] for robot in SIM_ROBOTS}

    async def feed(self, events: list[SimEvent], *, judged: bool = True) -> None:
        await self._feeder.send(events)
        self.produced += len(events)
        if judged:
            await self.settle(max(at for at, _ in events))

    async def settle(self, newest_at: int) -> None:
        monitor = self.running.monitor
        assert monitor is not None
        target = SIM_T0_MS + newest_at
        await self.running.wait_until(
            lambda: (
                _processed(self.running.worker) == self.produced
                and monitor.last_watermark_ms == target
            ),
            timeout_s=120,
        )
        states = await asyncio.to_thread(self._states)
        self.judged_at.append(newest_at)
        for robot, state in states.items():
            self.timeline[robot].append(state)

    async def feed_each_second(self, events: list[SimEvent], start_s: int, end_s: int) -> None:
        for second in range(start_s, end_s):
            await self.feed(_between(events, second, second + 1))

    def _states(self) -> dict[str, str]:
        # decode_responses=True: str values (redis-py types them as bytes | str).
        return {
            robot: cast(str | None, self._redis.hget(f"live:v1:robot:{robot}", "connectivity"))
            or ""
            for robot in SIM_ROBOTS
        }


def _changes(states: list[str]) -> list[str]:
    """The states with consecutive repeats collapsed."""
    return [state for index, state in enumerate(states) if index == 0 or states[index - 1] != state]


def test_a_network_drop_turns_one_robot_stale_offline_then_online_and_no_other(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis"
) -> None:
    """Phase 2 plan E5 with the simulator's own events: rbt-sim-amr-0003 loses its network from
    60 s to 90 s. Judged on event time, it is STALE 3 s after its last heartbeat (59.0 s) and
    OFFLINE after 10 s; its first heartbeat back sets ONLINE. The four others never leave ONLINE."""
    topic, group = "it.liveness-drop.v1", "it-liveness-drop"
    _create_topic(bootstrap, topic)
    events = _simulate(95, BOOT_1)

    async def scenario() -> tuple[_LivenessRun, LivenessMonitor]:
        running = _RunningWorker(bootstrap, redis_url, topic=topic, group=group, liveness=PACED)
        run = _LivenessRun(running, _Feeder(bootstrap, topic), sync_redis)
        running.start()
        try:
            await run.feed(_between(events, 0, 55))  # the quiet first part, at once
            await run.feed_each_second(events, 55, 95)
        finally:
            await running.stop()
        assert running.monitor is not None
        return run, running.monitor

    run, monitor = asyncio.run(scenario())
    dropped = run.timeline[DROPPED]
    assert _changes(dropped) == ["ONLINE", "STALE", "OFFLINE", "ONLINE"]
    first_at = {
        "STALE": run.judged_at[dropped.index("STALE")],
        "OFFLINE": run.judged_at[dropped.index("OFFLINE")],
        "ONLINE again": run.judged_at[dropped.index("ONLINE", dropped.index("OFFLINE"))],
    }
    # Each step ends at second k + 0.5 (the last telemetry of the second).
    assert first_at == {"STALE": 62_500, "OFFLINE": 69_500, "ONLINE again": 90_500}
    for robot in SIM_ROBOTS:
        if robot != DROPPED:
            assert set(run.timeline[robot]) == {"ONLINE"}, robot
    assert monitor.transitions == {STALE: 1, OFFLINE: 1}
    assert _live_validator().is_valid(sync_redis.hgetall(f"live:v1:robot:{DROPPED}"))


@pytest.mark.parametrize("crash", [False, True], ids=["graceful-stop", "crash-no-commit"])
def test_a_worker_restart_mid_run_moves_no_robot(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis", crash: bool
) -> None:
    """Phase 2 plan E6: worker A stops (gracefully, or as a crash that never committed); 20 s of
    events pile up; worker B starts and reads that backlog 20 records per poll, one partition
    ahead of another (after a crash, A's records come first again, dropped as duplicates). The
    lag gate keeps B from judging until it is caught up, so no robot leaves ONLINE."""
    topic, group = f"it.liveness-restart-{int(crash)}.v1", f"it-liveness-restart-{int(crash)}"
    _create_topic(bootstrap, topic)
    events = _simulate(50, BOOT_1)
    feeder = _Feeder(bootstrap, topic)

    async def scenario() -> tuple[_LivenessRun, _LivenessRun, LivenessMonitor, LivenessMonitor]:
        first = _RunningWorker(
            bootstrap, redis_url, topic=topic, group=group, liveness=PACED, commit_fails=crash
        )
        run_a = _LivenessRun(first, feeder, sync_redis)
        first.start()
        try:
            await run_a.feed(_between(events, 0, 15))
            await run_a.feed_each_second(events, 15, 20)
        finally:
            await first.stop()

        second = _RunningWorker(
            bootstrap, redis_url, topic=topic, group=group, liveness=PACED, batch_size=20
        )
        run_b = _LivenessRun(second, feeder, sync_redis)
        if crash:
            run_b.produced = run_a.produced  # nothing committed: B reads A's records again
        backlog = _between(events, 20, 40)
        await run_b.feed(backlog, judged=False)  # produced while no worker runs
        second.start()
        try:
            await run_b.settle(max(at for at, _ in backlog))
            await run_b.feed_each_second(events, 40, 50)
        finally:
            await second.stop()
        assert first.monitor is not None
        assert second.monitor is not None
        return run_a, run_b, first.monitor, second.monitor

    run_a, run_b, monitor_a, monitor_b = asyncio.run(scenario())
    for robot in SIM_ROBOTS:
        assert set(run_a.timeline[robot] + run_b.timeline[robot]) == {"ONLINE"}, robot
    assert monitor_a.transitions == {}
    assert monitor_b.transitions == {}
    assert monitor_b.checks > 0  # B did judge, once caught up
    if crash:  # A's records were redelivered to B, and dropped as already done
        assert run_b.running.worker.counts[Outcome.DUPLICATE] == run_a.produced


def test_a_simulator_restart_with_older_event_times_moves_no_robot(
    bootstrap: str, redis_url: str, sync_redis: "redis.Redis"
) -> None:
    """Phase 2 plan E6b (ADR-0018): the simulator restarts with a newer boot epoch; its scenario
    clock starts again at 2026-01-01T08:00:00, 50 s BEFORE the watermark. The watermark resets to
    the new run and the gate re-arms, so no robot leaves ONLINE."""
    topic, group = "it.liveness-sim-restart.v1", "it-liveness-sim-restart"
    _create_topic(bootstrap, topic)
    first_run, second_run = _simulate(50, BOOT_1), _simulate(20, BOOT_2)

    async def scenario() -> tuple[_LivenessRun, LivenessMonitor]:
        running = _RunningWorker(bootstrap, redis_url, topic=topic, group=group, liveness=PACED)
        run = _LivenessRun(running, _Feeder(bootstrap, topic), sync_redis)
        running.start()
        try:
            await run.feed(_between(first_run, 0, 45))
            await run.feed_each_second(first_run, 45, 50)
            await run.feed_each_second(second_run, 0, 20)
        finally:
            await running.stop()
        assert running.monitor is not None
        return run, running.monitor

    run, monitor = asyncio.run(scenario())
    for robot in SIM_ROBOTS:
        assert set(run.timeline[robot]) == {"ONLINE"}, robot
    assert monitor.transitions == {}
    assert monitor.tracker.boot_epoch == BOOT_2
    assert run.judged_at[-1] == 19_500  # judged on the new run's clock

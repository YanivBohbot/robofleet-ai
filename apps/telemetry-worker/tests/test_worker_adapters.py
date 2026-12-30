"""Adapter unit tests without infrastructure: Redis script arguments and error mapping, the Kafka
consumer wrapper over a fake AIOConsumer, config, health file and stop signals."""

import asyncio
import signal
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from confluent_kafka import KafkaError, KafkaException, TopicPartition
from pydantic import ValidationError
from redis.exceptions import (
    ClusterDownError,
    MasterDownError,
    NoPermissionError,
    OutOfMemoryError,
    ReadOnlyError,
    ResponseError,
    TryAgainError,
)
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from robofleet_contracts.common_v1_schema import ConnectivityState
from robofleet_telemetry_worker.config import WorkerSettings, describe_errors
from robofleet_telemetry_worker.external_systems import (
    CommitError,
    ConnectivityChange,
    ConnectivityResult,
    ConsumedRecord,
    StoreFatalError,
    StoreRejectedError,
    StoreUnavailableError,
    WriteResult,
)
from robofleet_telemetry_worker.health import HealthFile
from robofleet_telemetry_worker.kafka_consumer import (
    KafkaConsumerError,
    KafkaTelemetryConsumer,
    consumer_config,
)
from robofleet_telemetry_worker.live_state_update import LiveUpdate, event_digest
from robofleet_telemetry_worker.redis_store import (
    LAST_SEEN_KEY,
    RedisLiveStateStore,
    dedupe_key,
    robot_key,
    script_arguments,
)
from robofleet_telemetry_worker.stop_signals import install_stop_handlers

# --- Redis store -------------------------------------------------------------------------------


def _update(**overrides: Any) -> LiveUpdate:
    values: dict[str, Any] = {
        "robot_id": "rbt-a",
        "sequence": 7,
        "occurred_at_ms": 1_000_000,
        "set_fields": {"x_m": "1.0", "updated_at": "2026-01-01T00:00:00.000Z"},
        "delete_fields": ("temperature_c",),
        "last_seen_score_ms": 1234,
    }
    values.update(overrides)
    return LiveUpdate(**values)


EVENT_ID = "0193a7c4-0001-7000-8000-000000000001"


def _arguments(update: LiveUpdate, ttl_s: int = 900) -> tuple[list[str], list[str]]:
    return script_arguments(update, EVENT_ID, ttl_s)


def test_script_arguments_layout() -> None:
    keys, args = _arguments(_update(boot_epoch=1_796_981_400_000))
    assert keys == ["live:v1:robot:rbt-a", LAST_SEEN_KEY, f"dedupe:v1:rbt-a:{EVENT_ID}"]
    assert args == [
        "7",
        "1796981400000",
        "rbt-a",
        "1234",
        "2",
        "900",  # ARGV[6]: the dedupe mark's TTL, before the variable-length part
        event_digest(_update(boot_epoch=1_796_981_400_000)),  # ARGV[7]: the mark's value
        "x_m",
        "1.0",
        "updated_at",
        "2026-01-01T00:00:00.000Z",
        "temperature_c",
    ]


def test_script_arguments_without_heartbeat_score() -> None:
    _, args = _arguments(_update(last_seen_score_ms=None, delete_fields=()))
    assert args[1] == "0"  # no boot epoch: epoch 0
    assert args[3] == ""
    assert len(args) == 7 + 2 * 2


@pytest.mark.parametrize(
    "event_id",
    [
        "",
        "not-a-uuid",
        f"{EVENT_ID}x",
        f"{EVENT_ID}\n",
        "*",
        "0193a7c4-0001-7000-8000-00000000000g",
    ],
)
def test_dedupe_key_refuses_ids_outside_the_uuid_pattern(event_id: str) -> None:
    with pytest.raises(ValueError, match="Uuid"):
        dedupe_key("rbt-a", event_id)


def test_dedupe_key_is_scoped_to_the_robot_and_lower_cases_the_event_id() -> None:
    assert dedupe_key("rbt-a", EVENT_ID.upper()) == f"dedupe:v1:rbt-a:{EVENT_ID}"
    assert dedupe_key("rbt-b", EVENT_ID) != dedupe_key("rbt-a", EVENT_ID)
    with pytest.raises(ValueError, match="RobotId"):
        dedupe_key("rbt-a:x", EVENT_ID)


@pytest.mark.parametrize("ttl_s", [0, -1])
def test_script_arguments_refuse_a_ttl_below_one_second(ttl_s: int) -> None:
    with pytest.raises(ValueError, match="TTL"):
        _arguments(_update(), ttl_s)


@pytest.mark.parametrize("boot_epoch", [-1, 2**53])
def test_script_arguments_refuse_a_boot_epoch_outside_the_contract(boot_epoch: int) -> None:
    with pytest.raises(ValueError, match="boot_epoch"):
        _arguments(_update(boot_epoch=boot_epoch))


def test_script_arguments_refuse_last_boot_epoch_from_the_caller() -> None:
    with pytest.raises(ValueError, match="last_boot_epoch"):
        _arguments(_update(set_fields={"last_boot_epoch": "7"}))


@pytest.mark.parametrize("robot_id", ["rbt-A", "robot-1", "rbt-a:x", "rbt-", "rbt-a\n", "*"])
def test_robot_key_refuses_ids_outside_the_contract_pattern(robot_id: str) -> None:
    with pytest.raises(ValueError, match="RobotId"):
        robot_key(robot_id)


def test_script_arguments_refuse_last_sequence_from_the_caller() -> None:
    # The script writes last_sequence from ARGV[1] itself: one value, guarded and stored.
    with pytest.raises(ValueError, match="last_sequence"):
        _arguments(_update(set_fields={"last_sequence": "7"}))


def test_script_arguments_refuse_a_field_both_set_and_deleted() -> None:
    with pytest.raises(ValueError, match="both set and deleted"):
        _arguments(_update(delete_fields=("x_m",)))


class _FakePipeline:
    def __init__(self, owner: "_FakeRedis") -> None:
        self.owner = owner
        self.keys: list[str] = []

    def get(self, name: str) -> "_FakePipeline":
        self.keys.append(name)
        return self

    async def execute(self, raise_on_error: bool = True) -> list[Any]:
        self.owner.pipelines.append(list(self.keys))
        self.owner.raise_on_error.append(raise_on_error)
        if self.owner.error is not None:
            raise self.owner.error
        return [self.owner.values.get(key) for key in self.keys]


class _FakeRedis:
    def __init__(self, result: Any = ("applied", ""), error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls: list[tuple[list[str], list[str]]] = []
        self.closed = False
        self.values: dict[str, Any] = {}  # GET reply per key (absent: None); can be an error
        self.pipelines: list[list[str]] = []
        self.raise_on_error: list[bool] = []
        self.transactions: list[bool] = []
        # ZRANGEBYSCORE (the liveness monitor, H5): the reply, and each call's arguments.
        self.ranges: list[Any] = []
        self.range_calls: list[tuple[str, Any, Any, bool]] = []

    async def zrangebyscore(
        self, name: str, min: Any, max: Any, *, withscores: bool = False
    ) -> list[Any]:
        self.range_calls.append((name, min, max, withscores))
        if self.error is not None:
            raise self.error
        return list(self.ranges)

    def pipeline(self, transaction: bool = True) -> _FakePipeline:
        self.transactions.append(transaction)
        return _FakePipeline(self)

    def register_script(self, script: str) -> Any:
        assert "HGET" in script

        async def call(keys: list[str], args: list[str]) -> Any:
            self.calls.append((keys, args))
            if self.error is not None:
                raise self.error
            return self.result

        return call

    async def ping(self) -> bool:
        if self.error is not None:
            raise self.error
        return True

    async def aclose(self) -> None:
        self.closed = True


# 1_000_000 ms = 1970-01-01T00:16:40Z
@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (["applied", ""], WriteResult.APPLIED),
        (["new_epoch", "1970-01-01T00:20:00Z"], WriteResult.APPLIED_NEW_EPOCH),
        (["old_epoch", "1970-01-01T00:10:00Z"], WriteResult.STALE_OLD_EPOCH),
        (["stale", ""], WriteResult.STALE),  # stale, no last_seen_at stored
        (["stale", "1970-01-01T00:16:40Z"], WriteResult.STALE),  # same event time: a replay
        (["stale", "1970-01-01T00:20:00Z"], WriteResult.STALE),  # older event: out of order
        (["stale", "1970-01-01T00:10:00Z"], WriteResult.STALE_NEWER_EVENT_TIME),  # reset?
        (["stale", "garbage"], WriteResult.STALE),
    ],
)
def test_store_reports_the_script_verdict(result: Any, expected: WriteResult) -> None:
    fake = _FakeRedis(result=result)
    store = RedisLiveStateStore(fake)
    assert asyncio.run(store.apply(_update(), EVENT_ID)) is expected
    assert len(fake.calls) == 1


@pytest.mark.parametrize("result", [1, "", ["unknown", ""], [], None])
def test_store_treats_an_unexpected_script_reply_as_rejected(result: Any) -> None:
    # A reply outside the script's protocol is a bug, never silently "stale".
    store = RedisLiveStateStore(_FakeRedis(result=result))
    with pytest.raises(StoreRejectedError, match="unexpected"):
        asyncio.run(store.apply(_update(), EVENT_ID))


@pytest.mark.parametrize(
    "error",
    [
        RedisConnectionError("down"),
        RedisTimeoutError("slow"),
        ReadOnlyError("READONLY replica"),
        OutOfMemoryError("OOM command not allowed"),
    ],
)
def test_store_maps_transient_redis_errors_to_retryable(error: Exception) -> None:
    store = RedisLiveStateStore(_FakeRedis(error=error))
    with pytest.raises(StoreUnavailableError):
        asyncio.run(store.apply(_update(), EVENT_ID))
    with pytest.raises(StoreUnavailableError, match="ping"):
        asyncio.run(store.check())


def test_store_maps_a_wrongtype_reply_to_rejected_with_its_code_only() -> None:
    # The script's own type checks: the one record-caused refusal (DLQ). The reason is what goes
    # into the DLQ header: the error code only, never the reply (it names keys).
    error = ResponseError("WRONGTYPE live:v1:robot:rbt-a holds a string, not a hash")
    store = RedisLiveStateStore(_FakeRedis(error=error))
    with pytest.raises(StoreRejectedError) as caught:
        asyncio.run(store.apply(_update(), EVENT_ID))
    assert caught.value.reason == "WRONGTYPE"


@pytest.mark.parametrize(
    "error",
    [
        ResponseError("BUSY Redis is busy running a script"),
        ResponseError("MASTERDOWN Link with MASTER is down"),
        MasterDownError("MASTERDOWN Link with MASTER is down"),
        ClusterDownError("CLUSTERDOWN The cluster is down"),
        TryAgainError("TRYAGAIN Multiple keys request during rehashing"),
        ResponseError("LOADING Redis is loading the dataset in memory"),
    ],
)
def test_store_maps_server_side_transient_replies_to_retryable(error: Exception) -> None:
    # The server, not the record: retried, then a halt (exit 1). Never the DLQ (D4).
    store = RedisLiveStateStore(_FakeRedis(error=error))
    with pytest.raises(StoreUnavailableError):
        asyncio.run(store.apply(_update(), EVENT_ID))
    one_reply = _FakeRedis()
    one_reply.values = {f"dedupe:v1:rbt-a:{EVENT_ID}": error}
    with pytest.raises(StoreUnavailableError):
        asyncio.run(RedisLiveStateStore(one_reply).stored_digests([("rbt-a", EVENT_ID)]))


@pytest.mark.parametrize(
    "error",
    [
        NoPermissionError("NOPERM this user has no permissions to run the 'evalsha' command"),
        ResponseError("NOPERM no rights"),  # the code alone, whatever the class
        ResponseError("ERR Error running script (call to f_0123): user_script:12: boom"),
        ResponseError("ERR user_script:1"),
        ResponseError("NOSCRIPT No matching script"),
        ResponseError("live:v1:robot:rbt-a is odd"),  # no leading code
        ResponseError(""),
    ],
)
def test_store_maps_other_redis_error_replies_to_fatal_not_the_dlq(error: Exception) -> None:
    # Missing rights or a script bug refuse EVERY record: dead-lettering them would drain the
    # stream into the DLQ (D4). Halt with exit 1 instead, and never quote the reply.
    store = RedisLiveStateStore(_FakeRedis(error=error))
    with pytest.raises(StoreFatalError) as caught:
        asyncio.run(store.apply(_update(), EVENT_ID))
    assert "rbt-a" not in str(caught.value)
    assert "user_script" not in str(caught.value)


DIGEST = "0123456789abcdef0123456789abcdef"


def test_the_dedupe_check_is_one_pipelined_get_per_mark() -> None:
    other = "0193a7c4-0001-7000-8000-000000000002"
    third = "0193a7c4-0001-7000-8000-000000000003"
    fourth = "0193a7c4-0001-7000-8000-000000000004"
    fake = _FakeRedis()
    fake.values = {
        f"dedupe:v1:rbt-a:{EVENT_ID}": DIGEST,
        f"dedupe:v1:rbt-a:{third}": ResponseError("WRONGTYPE Operation against a key"),
        f"dedupe:v1:rbt-a:{fourth}": "1",  # not a digest this worker writes
    }
    store = RedisLiveStateStore(fake)

    stored = asyncio.run(
        store.stored_digests([("rbt-a", i) for i in (EVENT_ID, other, third, fourth)])
    )

    # A wrong-type mark reads as "not done": the record goes on, and the script refuses it.
    assert stored == [DIGEST, None, None, None]
    assert fake.pipelines == [[f"dedupe:v1:rbt-a:{i}" for i in (EVENT_ID, other, third, fourth)]]
    assert fake.transactions == [False]  # a plain pipeline: reads only, no MULTI
    assert fake.raise_on_error == [False]  # one key's WRONGTYPE must not fail the others


def test_the_dedupe_check_of_no_event_makes_no_call() -> None:
    fake = _FakeRedis()
    assert asyncio.run(RedisLiveStateStore(fake).stored_digests([])) == []
    assert fake.pipelines == []


@pytest.mark.parametrize(
    "error",
    [
        RedisConnectionError("down"),
        RedisTimeoutError("slow"),
        ReadOnlyError("READONLY replica"),
        OutOfMemoryError("OOM command not allowed"),
    ],
)
def test_the_dedupe_check_maps_transient_errors_to_retryable(error: Exception) -> None:
    whole = RedisLiveStateStore(_FakeRedis(error=error))
    with pytest.raises(StoreUnavailableError):
        asyncio.run(whole.stored_digests([("rbt-a", EVENT_ID)]))
    one_reply = _FakeRedis()
    one_reply.values = {f"dedupe:v1:rbt-a:{EVENT_ID}": error}
    with pytest.raises(StoreUnavailableError):
        asyncio.run(RedisLiveStateStore(one_reply).stored_digests([("rbt-a", EVENT_ID)]))


def test_a_refused_dedupe_check_is_fatal_not_a_poison_record() -> None:
    # e.g. NOPERM: not the fault of one record, so never a poison record.
    fake = _FakeRedis()
    fake.values = {f"dedupe:v1:rbt-a:{EVENT_ID}": ResponseError("NOPERM no rights for GET")}
    with pytest.raises(StoreFatalError):
        asyncio.run(RedisLiveStateStore(fake).stored_digests([("rbt-a", EVENT_ID)]))


def test_the_dedupe_check_refuses_an_id_outside_the_uuid_pattern() -> None:
    with pytest.raises(ValueError, match="Uuid"):
        asyncio.run(RedisLiveStateStore(_FakeRedis()).stored_digests([("rbt-a", "dedupe:*")]))


def test_the_store_passes_its_dedupe_ttl_and_the_digest_to_the_script() -> None:
    fake = _FakeRedis()
    update = _update()
    asyncio.run(RedisLiveStateStore(fake, dedupe_ttl_s=300).apply(update, EVENT_ID.upper()))
    keys, args = fake.calls[0]
    assert keys[2] == f"dedupe:v1:rbt-a:{EVENT_ID}"
    assert (args[5], args[6]) == ("300", event_digest(update))


# --- Redis store: liveness monitor (H5) --------------------------------------------------------

_NOW = datetime(2026, 12, 23, 10, 0, 0, 123000, tzinfo=UTC)


def test_silent_robots_is_one_zrangebyscore_up_to_the_bound_with_exact_integer_scores() -> None:
    fake = _FakeRedis()
    fake.ranges = [("rbt-a", 1_767_254_400_000.0), ("rbt-b", 1_767_254_401_500.0)]
    found = asyncio.run(RedisLiveStateStore(fake).silent_robots(1_767_254_402_000))
    assert fake.range_calls == [(LAST_SEEN_KEY, "-inf", 1_767_254_402_000, True)]
    assert found == [("rbt-a", 1_767_254_400_000), ("rbt-b", 1_767_254_401_500)]
    assert all(isinstance(score, int) for _robot, score in found)


def test_silent_robots_skips_members_this_worker_never_writes() -> None:
    # A member or score another client put there is never turned into a key or a transition.
    fake = _FakeRedis()
    fake.ranges = [
        ("rbt-a", 1_000.0),
        ("not a robot id", 1_000.0),
        ("rbt-b", 1_000.5),  # not a whole number of milliseconds
        ("rbt-c", float("-inf")),
        ("rbt-d", -5.0),
    ]
    assert asyncio.run(RedisLiveStateStore(fake).silent_robots(2_000)) == [("rbt-a", 1_000)]


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (RedisConnectionError("down"), StoreUnavailableError),
        (RedisTimeoutError("slow"), StoreUnavailableError),
        (ResponseError("LOADING Redis is loading"), StoreUnavailableError),
        (ResponseError("WRONGTYPE Operation against a key"), StoreRejectedError),
        (NoPermissionError("NOPERM no rights"), StoreFatalError),
    ],
)
def test_silent_robots_uses_the_live_write_error_classes(
    error: Exception, expected: type[Exception]
) -> None:
    with pytest.raises(expected):
        asyncio.run(RedisLiveStateStore(_FakeRedis(error=error)).silent_robots(2_000))


def test_set_connectivity_runs_the_compare_and_set_script_with_the_judged_score() -> None:
    fake = _FakeRedis(result=["moved", "ONLINE"])
    change = asyncio.run(
        RedisLiveStateStore(fake).set_connectivity(
            "rbt-a", 1_767_254_400_000, ConnectivityState.STALE, _NOW
        )
    )
    assert change == ConnectivityChange(ConnectivityResult.MOVED, "ONLINE")
    assert fake.calls == [
        (
            [robot_key("rbt-a"), LAST_SEEN_KEY],
            ["rbt-a", "1767254400000", "STALE", "2026-12-23T10:00:00.123Z"],
        )
    ]


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (["moved", ""], ConnectivityChange(ConnectivityResult.MOVED, "")),
        (["unchanged", "OFFLINE"], ConnectivityChange(ConnectivityResult.UNCHANGED, "OFFLINE")),
        (["fresher", ""], ConnectivityChange(ConnectivityResult.FRESHER, "")),
        (["no_hash", ""], ConnectivityChange(ConnectivityResult.NO_HASH, "")),
        # A value outside the contract, written by someone else: reported as unknown, not echoed.
        (["moved", "garbage"], ConnectivityChange(ConnectivityResult.MOVED, "")),
    ],
)
def test_set_connectivity_reports_the_script_verdict(
    reply: list[str], expected: ConnectivityChange
) -> None:
    store = RedisLiveStateStore(_FakeRedis(result=reply))
    change = asyncio.run(store.set_connectivity("rbt-a", 1_000, ConnectivityState.OFFLINE, _NOW))
    assert change == expected


@pytest.mark.parametrize("reply", [None, 1, ["moved"], ["bogus", ""], ["moved", 3]])
def test_set_connectivity_treats_a_reply_outside_the_protocol_as_rejected(reply: Any) -> None:
    store = RedisLiveStateStore(_FakeRedis(result=reply))
    with pytest.raises(StoreRejectedError, match="unexpected"):
        asyncio.run(store.set_connectivity("rbt-a", 1_000, ConnectivityState.STALE, _NOW))


@pytest.mark.parametrize("target", [ConnectivityState.ONLINE, ConnectivityState.UNKNOWN])
def test_set_connectivity_only_moves_forward_to_stale_or_offline(
    target: ConnectivityState,
) -> None:
    # ONLINE stays the heartbeat script's job (a fresh heartbeat), never the monitor's.
    fake = _FakeRedis(result=["moved", ""])
    with pytest.raises(ValueError, match="STALE or OFFLINE"):
        asyncio.run(RedisLiveStateStore(fake).set_connectivity("rbt-a", 1_000, target, _NOW))
    assert fake.calls == []


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (RedisConnectionError("down"), StoreUnavailableError),
        (ResponseError("WRONGTYPE Operation against a key"), StoreRejectedError),
        (ResponseError("ERR Error running script"), StoreFatalError),
    ],
)
def test_set_connectivity_uses_the_live_write_error_classes(
    error: Exception, expected: type[Exception]
) -> None:
    store = RedisLiveStateStore(_FakeRedis(error=error))
    with pytest.raises(expected):
        asyncio.run(store.set_connectivity("rbt-a", 1_000, ConnectivityState.STALE, _NOW))


# --- Kafka consumer ----------------------------------------------------------------------------


class _Message:
    def __init__(
        self,
        offset: int,
        value: bytes | None,
        error: KafkaError | None = None,
        *,
        key: bytes | None = None,
        headers: list[tuple[str, bytes | None]] | None = None,
    ) -> None:
        self._offset, self._value, self._error = offset, value, error
        self._key, self._headers = key, headers

    def key(self) -> bytes | None:
        return self._key

    def headers(self) -> list[tuple[str, bytes | None]] | None:
        return self._headers

    def error(self) -> KafkaError | None:
        return self._error

    def topic(self) -> str:
        return "robot.telemetry.v1"

    def partition(self) -> int:
        return 1

    def offset(self) -> int:
        return self._offset

    def value(self) -> bytes | None:
        return self._value


class _FakeAIOConsumer:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.subscribed: dict[str, Any] = {}
        self.messages: list[_Message] = []
        self.commit_result: list[TopicPartition] | Exception = []
        self.commits: list[list[TopicPartition]] = []
        self.seeks: list[TopicPartition] = []
        self.closed = False
        # Lag (H5), per partition number: position(), the cached (low, high) watermarks and the
        # committed offset. Absent = OFFSET_INVALID (-1001), as librdkafka reports it.
        self.positions: dict[int, int] = {}
        self.cached_marks: dict[int, tuple[int, int]] = {}
        self.committed_offsets: dict[int, int] = {}
        self.committed_calls = 0
        self.lag_error: Exception | None = None

    async def position(self, partitions: list[TopicPartition]) -> list[TopicPartition]:
        if self.lag_error is not None:
            raise self.lag_error
        return [
            TopicPartition(tp.topic, tp.partition, self.positions.get(tp.partition, -1001))
            for tp in partitions
        ]

    async def get_watermark_offsets(
        self,
        partition: TopicPartition,
        timeout: float | None = None,  # noqa: ASYNC109 (same name as the real API)
        cached: bool = False,
    ) -> tuple[int, int] | None:
        assert cached, "the lag check must never query the broker for the high watermark"
        return self.cached_marks.get(partition.partition, (-1001, -1001))

    async def committed(
        self,
        partitions: list[TopicPartition],
        timeout: float = -1,  # noqa: ASYNC109 (same name as the real API)
    ) -> list[TopicPartition]:
        self.committed_calls += 1
        return [
            TopicPartition(tp.topic, tp.partition, self.committed_offsets.get(tp.partition, -1001))
            for tp in partitions
        ]

    async def subscribe(self, topics: list[str], **callbacks: Any) -> None:
        self.subscribed = {"topics": topics, **callbacks}

    # Same keyword names as AIOConsumer.consume (num_messages, timeout).
    async def consume(self, num_messages: int, timeout: float) -> list[_Message]:  # noqa: ASYNC109
        batch, self.messages = self.messages, []
        return batch

    async def commit(self, *, offsets: list[TopicPartition], asynchronous: bool) -> Any:
        assert asynchronous is False
        self.commits.append(offsets)
        if isinstance(self.commit_result, Exception):
            raise self.commit_result
        return self.commit_result

    async def seek(self, partition: TopicPartition) -> None:
        self.seeks.append(partition)

    async def close(self) -> None:
        self.closed = True


def _consumer() -> tuple[KafkaTelemetryConsumer, list[_FakeAIOConsumer]]:
    made: list[_FakeAIOConsumer] = []

    def factory(config: dict[str, Any]) -> _FakeAIOConsumer:
        made.append(_FakeAIOConsumer(config))
        return made[-1]

    return KafkaTelemetryConsumer(consumer_config("127.0.0.1:1", "g", "c"), factory=factory), made


async def _no_assign(_partitions: list[tuple[str, int]]) -> None:
    return None


async def _no_revoke(_partitions: list[tuple[str, int]], _lost: bool) -> None:
    return None


def test_poll_batch_keeps_the_key_and_headers_for_the_dlq() -> None:
    consumer, made = _consumer()

    async def scenario() -> list[ConsumedRecord]:
        await consumer.start(_no_assign, _no_revoke)
        made[0].messages = [
            _Message(3, b"v", key=b"rbt-a", headers=[("trace", b"t-1"), ("empty", None)]),
            _Message(4, b"w"),
        ]
        return await consumer.poll_batch()

    first, second = asyncio.run(scenario())
    assert (first.key, first.headers) == (b"rbt-a", (("trace", b"t-1"), ("empty", None)))
    assert (second.key, second.headers) == (None, ())


class _UnreadableHeadersMessage(_Message):
    """A record whose header name is not UTF-8: the client raises while converting the headers."""

    def headers(self) -> list[tuple[str, bytes | None]] | None:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")


class _MalformedHeadersMessage(_Message):
    def headers(self) -> Any:
        return [("ok", b"1"), ("bad", 42)]


@pytest.mark.parametrize("message_class", [_UnreadableHeadersMessage, _MalformedHeadersMessage])
def test_unreadable_headers_are_dropped_and_flagged_not_a_crash(
    message_class: type[_Message],
) -> None:
    # Security review N1 of H4: a crash here would halt the worker on every restart.
    consumer, made = _consumer()

    async def scenario() -> list[ConsumedRecord]:
        await consumer.start(_no_assign, _no_revoke)
        made[0].messages = [message_class(3, b"v", key=b"rbt-a"), _Message(4, b"w")]
        return await consumer.poll_batch()

    first, second = asyncio.run(scenario())
    assert (first.value, first.key, first.headers, first.headers_dropped) == (
        b"v",
        b"rbt-a",
        (),
        True,
    )
    assert (second.headers, second.headers_dropped) == ((), False)


def test_consumer_config_commits_manually_from_earliest() -> None:
    config = consumer_config("127.0.0.1:9092", "telemetry-ingest", "w-1")
    assert config["enable.auto.commit"] is False
    assert config["auto.offset.reset"] == "earliest"
    assert config["group.id"] == "telemetry-ingest"
    assert config["bootstrap.servers"] == "127.0.0.1:9092"


def test_consumer_config_bounds_the_prefetch_memory() -> None:
    config = consumer_config("127.0.0.1:9092", "telemetry-ingest", "w-1")
    assert config["queued.max.messages.kbytes"] == 16_384
    assert config["fetch.max.bytes"] == 16 * 1024 * 1024
    # The installed librdkafka accepts both names (it refuses an unknown property at creation).
    from confluent_kafka import Consumer

    # An unreachable address and a throwaway group: no broker is ever contacted.
    probe = consumer_config("127.0.0.1:1", "unit-config-probe", "probe")
    Consumer({k: v for k, v in probe.items() if k != "logger"}).close()


def test_consumer_subscribes_with_coroutine_callbacks() -> None:
    consumer, made = _consumer()
    asyncio.run(consumer.start(_no_assign, _no_revoke))
    fake = made[0]
    assert fake.subscribed["topics"] == ["robot.telemetry.v1"]
    for name in ("on_assign", "on_revoke", "on_lost"):
        assert asyncio.iscoroutinefunction(fake.subscribed[name])
    assert asyncio.iscoroutinefunction(fake.config["error_cb"])


def test_poll_batch_maps_messages_and_skips_non_fatal_errors() -> None:
    consumer, made = _consumer()

    async def scenario() -> list[Any]:
        await consumer.start(_no_assign, _no_revoke)
        made[0].messages = [
            _Message(3, b"a"),
            _Message(4, None, KafkaError(KafkaError._TRANSPORT)),
            _Message(5, b"b"),
        ]
        return await consumer.poll_batch()

    records = asyncio.run(scenario())
    assert [(r.partition, r.offset, r.value) for r in records] == [(1, 3, b"a"), (1, 5, b"b")]


def test_poll_batch_raises_on_a_fatal_error() -> None:
    consumer, made = _consumer()

    async def scenario() -> None:
        await consumer.start(_no_assign, _no_revoke)
        made[0].messages = [_Message(1, None, KafkaError(KafkaError._FATAL, "boom", fatal=True))]
        await consumer.poll_batch()

    with pytest.raises(KafkaConsumerError):
        asyncio.run(scenario())


def test_commit_sends_explicit_next_offsets() -> None:
    consumer, made = _consumer()

    async def scenario() -> None:
        await consumer.start(_no_assign, _no_revoke)
        await consumer.commit({("robot.telemetry.v1", 0): 11, ("robot.telemetry.v1", 2): 4})

    asyncio.run(scenario())
    sent = made[0].commits[0]
    assert [(tp.topic, tp.partition, tp.offset) for tp in sent] == [
        ("robot.telemetry.v1", 0, 11),
        ("robot.telemetry.v1", 2, 4),
    ]


@pytest.mark.parametrize("kind", ["exception", "partition-error"])
def test_commit_failures_become_commit_error(kind: str) -> None:
    consumer, made = _consumer()

    async def scenario() -> None:
        await consumer.start(_no_assign, _no_revoke)
        if kind == "exception":
            made[0].commit_result = KafkaException(KafkaError(KafkaError.REBALANCE_IN_PROGRESS))
        else:
            # TopicPartition.error is read-only from Python; a stand-in carries the same fields.
            failed = SimpleNamespace(
                topic="robot.telemetry.v1",
                partition=0,
                offset=11,
                error=KafkaError(KafkaError.ILLEGAL_GENERATION),
            )
            made[0].commit_result = [failed]  # type: ignore[list-item]
        await consumer.commit({("robot.telemetry.v1", 0): 11})

    with pytest.raises(CommitError):
        asyncio.run(scenario())


def test_rebalance_callbacks_reach_the_worker_hooks() -> None:
    consumer, made = _consumer()
    seen: list[tuple[list[tuple[str, int]], bool]] = []
    assigned: list[list[tuple[str, int]]] = []

    async def hook(partitions: list[tuple[str, int]], lost: bool) -> None:
        seen.append((partitions, lost))

    async def on_assign(partitions: list[tuple[str, int]]) -> None:
        assigned.append(partitions)

    async def scenario() -> None:
        await consumer.start(on_assign, hook)
        callbacks = made[0].subscribed
        await callbacks["on_assign"](made[0], [TopicPartition("t", 0), TopicPartition("t", 1)])
        await callbacks["on_revoke"](made[0], [TopicPartition("t", 1)])
        await callbacks["on_lost"](made[0], [TopicPartition("t", 2)])
        await consumer.close()

    asyncio.run(scenario())
    assert assigned == [[("t", 0), ("t", 1)]]
    assert seen == [([("t", 1)], False), ([("t", 2)], True)]
    assert made[0].closed


def test_rewind_seeks_each_partition_to_its_first_unhandled_offset() -> None:
    consumer, made = _consumer()

    async def scenario() -> None:
        await consumer.start(_no_assign, _no_revoke)
        await consumer.rewind({("robot.telemetry.v1", 0): 12, ("robot.telemetry.v1", 2): 5})

    asyncio.run(scenario())
    assert [(tp.topic, tp.partition, tp.offset) for tp in made[0].seeks] == [
        ("robot.telemetry.v1", 0, 12),
        ("robot.telemetry.v1", 2, 5),
    ]


# --- Kafka consumer: lag (H5) ------------------------------------------------------------------

_T = "robot.telemetry.v1"


async def _assigned_consumer(partitions: list[int]) -> tuple[KafkaTelemetryConsumer, Any]:
    consumer, made = _consumer()
    await consumer.start(_no_assign, _no_revoke)
    fake = made[0]
    await fake.subscribed["on_assign"](fake, [TopicPartition(_T, p) for p in partitions])
    return consumer, fake


def test_caught_up_when_every_owned_partition_is_read_to_its_cached_high_watermark() -> None:
    async def scenario() -> list[bool]:
        consumer, fake = await _assigned_consumer([0, 1])
        fake.positions = {0: 40, 1: 7}
        fake.cached_marks = {0: (0, 40), 1: (0, 9)}
        behind = await consumer.caught_up()
        fake.positions[1] = 9
        return [behind, await consumer.caught_up()]

    assert asyncio.run(scenario()) == [False, True]


def test_not_caught_up_before_the_first_fetch_or_without_a_partition() -> None:
    async def scenario() -> list[bool]:
        consumer, made = _consumer()
        await consumer.start(_no_assign, _no_revoke)
        nothing_owned = await consumer.caught_up()
        await made[0].subscribed["on_assign"](made[0], [TopicPartition(_T, 0)])
        return [nothing_owned, await consumer.caught_up()]  # cached marks still -1001

    assert asyncio.run(scenario()) == [False, False]


def test_a_partition_with_nothing_read_yet_compares_its_committed_offset_once() -> None:
    # librdkafka reports position -1001 until a record of the partition is consumed, even when
    # there is nothing new to read (measured on apache/kafka:4.4.0): the committed offset is where
    # the fetch starts. It is fetched once per assignment, not on every poll.
    async def scenario() -> tuple[list[bool], int]:
        consumer, fake = await _assigned_consumer([0])
        fake.cached_marks = {0: (0, 50)}
        fake.committed_offsets = {0: 50}
        results = [await consumer.caught_up(), await consumer.caught_up()]
        return results, fake.committed_calls

    assert asyncio.run(scenario()) == ([True, True], 1)


def test_the_unread_partitions_share_one_committed_offset_query() -> None:
    # The worst-case budget: one OffsetFetch (one timeout), not one per partition.
    async def scenario() -> tuple[bool, int]:
        consumer, fake = await _assigned_consumer([0, 1, 2])
        fake.cached_marks = {0: (0, 10), 1: (0, 20), 2: (0, 0)}
        fake.committed_offsets = {0: 10, 1: 20}  # partition 2: never committed, empty
        return await consumer.caught_up(), int(fake.committed_calls)

    assert asyncio.run(scenario()) == (True, 1)


def test_a_partition_behind_its_committed_offset_is_not_caught_up() -> None:
    async def scenario() -> bool:
        consumer, fake = await _assigned_consumer([0])
        fake.cached_marks = {0: (0, 50)}
        fake.committed_offsets = {0: 20}
        return await consumer.caught_up()

    assert asyncio.run(scenario()) is False


def test_a_never_committed_partition_starts_at_its_low_watermark() -> None:
    # auto.offset.reset=earliest: an empty partition (low == high) is caught up.
    async def scenario() -> list[bool]:
        consumer, fake = await _assigned_consumer([0, 1])
        fake.cached_marks = {0: (0, 0), 1: (3, 8)}
        first = await consumer.caught_up()
        consumer2, fake2 = await _assigned_consumer([1])
        fake2.cached_marks = {1: (8, 8)}  # retention deleted everything before offset 8
        return [first, await consumer2.caught_up()]

    assert asyncio.run(scenario()) == [False, True]


def test_a_rewind_and_a_new_assignment_forget_the_cached_start_offset() -> None:
    async def scenario() -> int:
        consumer, fake = await _assigned_consumer([0])
        fake.cached_marks = {0: (0, 50)}
        fake.committed_offsets = {0: 50}
        await consumer.caught_up()
        await consumer.rewind({(_T, 0): 30})
        await consumer.caught_up()
        await fake.subscribed["on_revoke"](fake, [TopicPartition(_T, 0)])
        await fake.subscribed["on_assign"](fake, [TopicPartition(_T, 0)])
        await consumer.caught_up()
        return int(fake.committed_calls)

    assert asyncio.run(scenario()) == 3


def test_a_failed_lag_query_reads_as_not_caught_up() -> None:
    async def scenario() -> bool:
        consumer, fake = await _assigned_consumer([0])
        fake.lag_error = KafkaException(KafkaError(KafkaError._TRANSPORT))
        return await consumer.caught_up()

    assert asyncio.run(scenario()) is False


# --- config ------------------------------------------------------------------------------------

_ENV_NAMES = (
    "KAFKA_BOOTSTRAP_SERVERS",
    "TELEMETRY_GROUP_ID",
    "REDIS_URL",
    "REDIS_PASSWORD",
    "WORKER_HEALTH_FILE",
    "TELEMETRY_COMMIT_EVERY_RECORDS",
    "TELEMETRY_COMMIT_INTERVAL_MS",
    "TELEMETRY_DLQ_TOPIC",
    "LIVENESS_STALE_AFTER_S",
    "LIVENESS_OFFLINE_AFTER_S",
    "LIVENESS_FALLBACK_AFTER_S",
)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_settings_defaults(clean_env: pytest.MonkeyPatch) -> None:
    settings = WorkerSettings()
    assert settings.kafka_bootstrap_servers == "127.0.0.1:9092"
    assert settings.telemetry_group_id == "telemetry-ingest"
    assert settings.redis_url == "redis://127.0.0.1:6379"
    assert settings.redis_password_value() is None
    assert settings.telemetry_commit_every_records == 100
    assert settings.telemetry_dedupe_ttl_s == 900
    assert settings.telemetry_dlq_topic == "dlq.telemetry-ingest"
    liveness = (
        settings.liveness_stale_after_s,
        settings.liveness_offline_after_s,
        settings.liveness_fallback_after_s,
    )
    assert liveness == (3, 10, 0)


def test_the_liveness_thresholds_can_be_set(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("LIVENESS_STALE_AFTER_S", "5")
    clean_env.setenv("LIVENESS_OFFLINE_AFTER_S", "30")
    clean_env.setenv("LIVENESS_FALLBACK_AFTER_S", "600")
    settings = WorkerSettings()
    assert (settings.liveness_stale_after_s, settings.liveness_offline_after_s) == (5, 30)
    assert settings.liveness_fallback_after_s == 600


def test_the_dlq_topic_can_be_set(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("TELEMETRY_DLQ_TOPIC", "dlq.other-group")
    assert WorkerSettings().telemetry_dlq_topic == "dlq.other-group"


def test_settings_from_env_and_empty_means_unset(
    clean_env: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    clean_env.setenv("REDIS_PASSWORD", "test-only-secret")
    clean_env.setenv("TELEMETRY_GROUP_ID", "")
    clean_env.setenv("WORKER_HEALTH_FILE", str(tmp_path / "w.health"))
    settings = WorkerSettings()
    assert settings.redis_password_value() == "test-only-secret"
    assert "test-only-secret" not in repr(settings)
    assert settings.telemetry_group_id == "telemetry-ingest"
    assert settings.worker_health_file == tmp_path / "w.health"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("REDIS_URL", "redis://:test-only-secret@127.0.0.1:6379"),
        ("REDIS_URL", "http://127.0.0.1:6379"),
        ("TELEMETRY_COMMIT_EVERY_RECORDS", "0"),
        ("TELEMETRY_DEDUPE_TTL_S", "299"),  # below max.poll.interval.ms (300 s)
        ("TELEMETRY_DEDUPE_TTL_S", "3601"),
        ("TELEMETRY_DLQ_TOPIC", "dlq telemetry"),  # not a Kafka topic name
        ("TELEMETRY_DLQ_TOPIC", "robot.telemetry.v1"),  # the input topic itself: a loop
        ("TELEMETRY_DLQ_TOPIC", "fleet.events.v1"),  # any other business topic
        ("TELEMETRY_DLQ_TOPIC", "dlq."),  # the prefix alone
        ("LIVENESS_STALE_AFTER_S", "1"),  # shorter than two 1 Hz heartbeats
        ("LIVENESS_STALE_AFTER_S", "301"),
        ("LIVENESS_OFFLINE_AFTER_S", "3"),  # not above the default stale threshold (3 s)
        ("LIVENESS_OFFLINE_AFTER_S", "3601"),
        ("LIVENESS_FALLBACK_AFTER_S", "-1"),
        ("LIVENESS_FALLBACK_AFTER_S", "3601"),
    ],
)
def test_invalid_settings_name_the_variable_without_echoing_it(
    clean_env: pytest.MonkeyPatch, name: str, value: str
) -> None:
    clean_env.setenv(name, value)
    with pytest.raises(ValidationError) as caught:
        WorkerSettings()
    lines = describe_errors(caught.value)
    assert lines
    assert lines[0].startswith(f"{name}:")
    assert all("test-only-secret" not in line for line in lines)


def test_the_offline_threshold_must_be_above_the_stale_one(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("LIVENESS_STALE_AFTER_S", "20")
    clean_env.setenv("LIVENESS_OFFLINE_AFTER_S", "20")
    with pytest.raises(ValidationError) as caught:
        WorkerSettings()
    assert describe_errors(caught.value) == [
        "LIVENESS_OFFLINE_AFTER_S: Value error, must be greater than LIVENESS_STALE_AFTER_S"
    ]


# --- health file and signals -------------------------------------------------------------------


def test_health_file_beats_and_clears(tmp_path: Path) -> None:
    health = HealthFile(tmp_path / "worker.health")

    async def scenario() -> None:
        await health.beat()
        assert health.path.read_text(encoding="utf-8").strip().endswith("+00:00")
        await health.clear()
        await health.clear()  # idempotent

    asyncio.run(scenario())
    assert not health.path.exists()


def test_sigint_sets_the_stop_event_and_handlers_are_removed() -> None:
    before = signal.getsignal(signal.SIGINT)

    async def scenario() -> bool:
        stop = asyncio.Event()
        remove = install_stop_handlers(asyncio.get_running_loop(), stop)
        try:
            signal.raise_signal(signal.SIGINT)
            await asyncio.wait_for(stop.wait(), timeout=5)
            return stop.is_set()
        finally:
            remove()

    assert asyncio.run(scenario())
    if sys.platform == "win32":
        assert signal.getsignal(signal.SIGINT) == before


def test_log_lines_outside_a_record_carry_the_run_id() -> None:
    import io
    import json
    import logging

    from robofleet_telemetry_worker import logs

    stream = io.StringIO()
    logs.configure_logging(stream, level=logging.INFO)
    logs.set_run_id("run-1")
    try:
        logs.get_logger("t").info("outside")
        token = logs.correlation_id_var.set("event-7")
        logs.get_logger("t").info("inside")
        logs.correlation_id_var.reset(token)
    finally:
        logs._run_id = None
    first, second = (json.loads(line) for line in stream.getvalue().splitlines())
    assert first["correlation_id"] == "run-1"
    assert second["correlation_id"] == "event-7"


def test_main_exits_2_on_a_config_error_without_echoing_the_value(
    clean_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from robofleet_telemetry_worker.__main__ import main

    clean_env.setenv("REDIS_URL", "redis://:test-only-secret@127.0.0.1:6379")
    assert main() == 2
    err = capsys.readouterr().err
    assert "robofleet-telemetry-worker: error: REDIS_URL:" in err
    assert "test-only-secret" not in err


def test_a_revoke_fired_by_close_can_still_commit() -> None:
    # librdkafka revokes the partitions while the consumer closes; the worker's hook then commits
    # anything still pending (e.g. after a failed shutdown commit). That commit must go through.
    consumer, made = _consumer()

    async def hook(partitions: list[tuple[str, int]], lost: bool) -> None:
        await consumer.commit({partitions[0]: 42})

    async def scenario() -> None:
        await consumer.start(_no_assign, hook)
        fake = made[0]
        on_revoke = fake.subscribed["on_revoke"]

        async def close_with_revoke() -> None:
            await on_revoke(fake, [TopicPartition("robot.telemetry.v1", 0)])
            fake.closed = True

        fake.close = close_with_revoke  # type: ignore[method-assign]
        await consumer.close()
        await consumer.close()  # idempotent

    asyncio.run(scenario())
    assert [(tp.partition, tp.offset) for tp in made[0].commits[0]] == [(0, 42)]
    assert made[0].closed

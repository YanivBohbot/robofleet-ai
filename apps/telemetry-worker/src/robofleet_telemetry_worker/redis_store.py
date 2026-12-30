"""Redis adapter of LiveStateStore: one Lua script per update (ADR-0007: the worker is the single
writer of `live:v1:*` and `dedupe:v1:*`).

The script makes the (boot_epoch, sequence) guard atomic (ADR-0018). In order:
1. It checks the key types (hash or none; the dedupe mark, string or none; for a heartbeat,
   sorted set or none) and errors out BEFORE any write, so a wrong-type key can never leave a
   half-applied update.
2. It reads `last_boot_epoch` (absent: "0", a hash written before ADR-0018) and `last_sequence`,
   and compares the pairs lexicographically:
   - newer boot epoch: applied, verdict `new_epoch` (the producer restarted; its sequence may be
     back at 0);
   - older boot epoch: refused, verdict `old_epoch` (a replay from before the restart);
   - same boot epoch: the plain sequence guard, applied only if the sequence is greater, else
     `stale`. A stale reply carries the stored `last_seen_at` (or ""), so the caller can spot a
     producer that reset its counter without a new boot epoch (stale sequence, newer event time).
   With no `last_sequence` stored, the update is applied (`applied`).
3. `live:v1:last_seen` (sorted set): within one boot epoch a heartbeat does `ZADD GT` (the score
   never moves back). A newer boot epoch first drops the previous epoch's score: a heartbeat sets
   it with a plain `ZADD`, a telemetry event (no liveness meaning) removes it with `ZREM`. A
   restarted simulator replays its scenario clock, so its event times can be OLDER than the stored
   score, and `GT` alone would freeze it. Telemetry of a newer epoch checks the set's type before
   the ZREM, still before any write.
4. HSET `last_sequence` and `last_boot_epoch` (from ARGV, the very values just compared) plus the
   set fields, then HDEL the deleted ones.
5. Dedupe (Phase 2 step H3): `SET dedupe:v1:{robot_id}:{event_id} <digest> NX EX <ttl>` on EVERY
   verdict, the
   refused ones (`stale`, `old_epoch`) included. The worker calls the script only once the event's
   history document is stored, so the mark means "document stored and live write done", and it is
   set in the same atomic step as the live write. NX: a lost reply retried keeps the first TTL.
   Marking before the history insert could lose a document (a crash after the mark makes the
   redelivery a "duplicate"); marking here, last, risks one duplicate document instead (a crash
   between the insert and this script), which ADR-0006 accepts.

The reply is a two-item array: {verdict, stored last_seen_at or ""}.

Sequences and boot epochs are compared as canonical decimal strings (no sign, no leading zero):
longer is greater, then byte by byte with `string.byte` (locale-proof, unlike Lua's `<` on
strings, which uses strcoll). That stays exact for any integer, where Lua numbers (doubles) lose
precision past 2^53.

The mark is scoped to the robot (`dedupe:v1:{robot_id}:{event_id}`, the event_id lower-cased) and
holds the event's digest (`event_digest`), not `1`: a producer that reuses another robot's
event_id gets another key, and one that reuses an id of the same robot with other content is a
collision (processed), not a duplicate (security review S1 of H3). First writer wins (NX).

The dedupe pre-check (`stored_digests`) is one pipelined `GET` per mark, not `EXISTS`: EXISTS is 1
for a key of any type, so a wrong-type `dedupe:v1:*` key would silently drop the record as a
"duplicate". GET returns the stored digest, or None when there is none; a wrong-type key answers
WRONGTYPE for that key alone, read as None ("not done"): the record goes on, and the script above
refuses it (WRONGTYPE: the record goes to the DLQ, like the other wrong-type keys).

Retries and errors: redis-py's own retry is switched off (`Retry(NoBackoff(), 0)`), so the worker's
bounded backoff is the only retry layer.
Only a refusal caused by the record (or by its keys) may send it to the DLQ: an error that refuses
EVERY record would otherwise drain the whole stream into the DLQ (decision D4, security review S1
of H4). `classify_error` maps an error reply by its class and its leading code:
- Connection errors, timeouts and the server-side transient replies (`READONLY` replica failover,
  `OOM`, `BUSY` script running, `LOADING`, `MASTERDOWN`, `CLUSTERDOWN`, `TRYAGAIN`):
  `StoreUnavailableError`, retried, then a halt (exit 1).
- `WRONGTYPE` (the script's own type checks: a key of this robot holds another type) and a reply
  outside the script's protocol: `StoreRejectedError`, which sends the record to the DLQ (Phase 2
  step H4). Its `reason` is the error code only (`WRONGTYPE`, `unexpected_reply`), the one part
  that goes into the DLQ header: the reply itself names keys and is only logged.
- Anything else (`NOPERM` missing rights, `ERR Error running script` a Lua bug, `NOSCRIPT`, an
  unknown code): `StoreFatalError`, exit 1 without committing that record. Its message is the
  class and code only.
A lost reply after a successful write is harmless: the retry finds the pair stored, "stale".
The dedupe pre-check uses the same mapping, except that WRONGTYPE reads as "not done".

Liveness (Phase 2 step H5, ADR-0022): `silent_robots` is one `ZRANGEBYSCORE live:v1:last_seen -inf
<bound> WITHSCORES`; `set_connectivity` runs a second script (`SET_CONNECTIVITY_LUA`), a
compare-and-set on the robot's score: it moves `connectivity` forward only (ONLINE or UNKNOWN ->
STALE -> OFFLINE, never OFFLINE -> STALE) and only while the score is still the one the monitor
judged, so a heartbeat applied in between wins. It never creates a hash. The live-update script
above still sets ONLINE on every heartbeat, unchanged. The same `classify_error` mapping applies;
the monitor turns those errors into skipped rounds, never DLQ records.

Single Redis node only: the three keys do not share a hash slot, so this script would need hash tags
before any move to Redis Cluster.
"""

import math
import re
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Any, Protocol

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import (
    ClusterDownError,
    NoPermissionError,
    OutOfMemoryError,
    ReadOnlyError,
    RedisError,
    ResponseError,
    TryAgainError,
)

from robofleet_contracts.common_v1_schema import ConnectivityState

from .external_systems import (
    ConnectivityChange,
    ConnectivityResult,
    MarkKey,
    StoreFatalError,
    StoreRejectedError,
    StoreUnavailableError,
    WriteResult,
)
from .live_state_update import LiveUpdate, epoch_ms, event_digest, format_timestamp

ROBOT_KEY_PREFIX = "live:v1:robot:"
LAST_SEEN_KEY = "live:v1:last_seen"
DEDUPE_KEY_PREFIX = "dedupe:v1:"
_DIGEST = re.compile(r"^[0-9a-f]{32}$")
DEFAULT_DEDUPE_TTL_S = 900
# Same pattern as common.v1 Uuid (event_id): checked again before a key is built from it.
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
# Same pattern as common.v1 RobotId: checked again here, before a key is built from it.
_ROBOT_ID = re.compile(r"^rbt-[a-z0-9-]{1,40}$")
_CANONICAL_SEQUENCE = re.compile(r"^(0|[1-9][0-9]*)$")
# The error code a Redis error reply starts with (WRONGTYPE, ERR, NOSCRIPT, BUSY...).
_ERROR_CODE = re.compile(r"^[A-Z][A-Z_]{1,31}$")
# Error replies of a server that cannot serve right now (retryable). The classes are those redis-py
# 8.2 maps these codes to (MasterDownError is a ClusterDownError); BUSY has no class of its own.
_TRANSIENT_CODES = frozenset(
    {"READONLY", "OOM", "BUSY", "LOADING", "MASTERDOWN", "CLUSTERDOWN", "TRYAGAIN"}
)
_TRANSIENT_CLASSES = (ReadOnlyError, OutOfMemoryError, ClusterDownError, TryAgainError)
MAX_BOOT_EPOCH = 2**53 - 1  # the contract's maximum (exact in every language)
_SCRIPT_FIELDS = ("last_sequence", "last_boot_epoch")  # written by the script, from ARGV

# KEYS[1] live:v1:robot:{robot_id}   KEYS[2] live:v1:last_seen
# KEYS[3] dedupe:v1:{robot_id}:{event_id} (the event_id lower-cased)
# ARGV[1] sequence   ARGV[2] boot_epoch ("0" when the event has none)   ARGV[3] robot_id
# ARGV[4] last_seen score in epoch ms ("" = not a heartbeat)   ARGV[5] n = number of fields to set
# ARGV[6] dedupe mark TTL in seconds   ARGV[7] the event's digest (the mark's value)
# ARGV[8 .. 7+2n] field, value pairs   then: fields to delete
APPLY_UPDATE_LUA = """
local robot_type = redis.call('TYPE', KEYS[1])['ok']
if robot_type ~= 'hash' and robot_type ~= 'none' then
  return redis.error_reply('WRONGTYPE ' .. KEYS[1] .. ' holds a ' .. robot_type .. ', not a hash')
end
local mark_type = redis.call('TYPE', KEYS[3])['ok']
if mark_type ~= 'string' and mark_type ~= 'none' then
  return redis.error_reply('WRONGTYPE ' .. KEYS[3] .. ' holds a ' .. mark_type .. ', not a string')
end
-- Mark the event done (H3). Called only after every type check, on every verdict.
local function mark_done()
  redis.call('SET', KEYS[3], ARGV[7], 'NX', 'EX', ARGV[6])
end
local function zset_type_error()
  local seen_type = redis.call('TYPE', KEYS[2])['ok']
  if seen_type ~= 'zset' and seen_type ~= 'none' then
    return redis.error_reply('WRONGTYPE ' .. KEYS[2] .. ' holds a ' .. seen_type .. ', not a zset')
  end
  return nil
end
local heartbeat = ARGV[4] ~= ''
if heartbeat then
  local err = zset_type_error()
  if err then
    return err
  end
end

-- a > b for canonical non-negative decimal strings, without locale-dependent string compare
local function greater(a, b)
  if #a ~= #b then
    return #a > #b
  end
  for i = 1, #a do
    local x, y = string.byte(a, i), string.byte(b, i)
    if x ~= y then
      return x > y
    end
  end
  return false
end

local verdict = 'applied'
local stored = redis.call('HGET', KEYS[1], 'last_sequence')
if stored then
  local stored_epoch = redis.call('HGET', KEYS[1], 'last_boot_epoch') or '0'
  if greater(ARGV[2], stored_epoch) then
    verdict = 'new_epoch'
  elseif greater(stored_epoch, ARGV[2]) then
    mark_done()
    return {'old_epoch', redis.call('HGET', KEYS[1], 'last_seen_at') or ''}
  elseif not greater(ARGV[1], stored) then
    mark_done()
    return {'stale', redis.call('HGET', KEYS[1], 'last_seen_at') or ''}
  end
end
local new_epoch = verdict == 'new_epoch'
if new_epoch and not heartbeat then
  local err = zset_type_error()
  if err then
    return err
  end
end
mark_done()
if heartbeat then
  if new_epoch then
    redis.call('ZADD', KEYS[2], ARGV[4], ARGV[3])
  else
    redis.call('ZADD', KEYS[2], 'GT', ARGV[4], ARGV[3])
  end
elseif new_epoch then
  redis.call('ZREM', KEYS[2], ARGV[3])
end
local n = tonumber(ARGV[5])
local fields = {'last_sequence', ARGV[1], 'last_boot_epoch', ARGV[2]}
for i = 8, 7 + 2 * n do
  fields[#fields + 1] = ARGV[i]
end
redis.call('HSET', KEYS[1], unpack(fields))
local first_delete = 8 + 2 * n
if #ARGV >= first_delete then
  redis.call('HDEL', KEYS[1], unpack(ARGV, first_delete))
end
return {verdict, ''}
"""

# Liveness compare-and-set (Phase 2 step H5, ADR-0022): move one robot's `connectivity` FORWARD
# (ONLINE/UNKNOWN -> STALE -> OFFLINE) only if its `live:v1:last_seen` score is still the one the
# monitor judged. A heartbeat applied after the monitor's ZRANGEBYSCORE has raised the score (or a
# newer boot epoch has dropped it), so it always wins: `fresher`, nothing written. It never creates
# a hash (a hash with only `connectivity` would break live.v1's required fields): `no_hash`. Key
# types are checked before any read or write. Scores are compared with tonumber(): epoch
# milliseconds stay below 2^53, exact in a double.
# KEYS[1] live:v1:robot:{robot_id}   KEYS[2] live:v1:last_seen
# ARGV[1] robot_id   ARGV[2] judged score (integer epoch ms)   ARGV[3] target (STALE or OFFLINE)
# ARGV[4] updated_at (the worker's wall clock, RFC 3339 UTC)
# Reply: {verdict, connectivity stored before ("" if none)}.
SET_CONNECTIVITY_LUA = """
local robot_type = redis.call('TYPE', KEYS[1])['ok']
if robot_type ~= 'hash' and robot_type ~= 'none' then
  return redis.error_reply('WRONGTYPE ' .. KEYS[1] .. ' holds a ' .. robot_type .. ', not a hash')
end
local seen_type = redis.call('TYPE', KEYS[2])['ok']
if seen_type ~= 'zset' and seen_type ~= 'none' then
  return redis.error_reply('WRONGTYPE ' .. KEYS[2] .. ' holds a ' .. seen_type .. ', not a zset')
end
local score = redis.call('ZSCORE', KEYS[2], ARGV[1])
if not score or tonumber(score) ~= tonumber(ARGV[2]) then
  return {'fresher', ''}
end
if redis.call('HEXISTS', KEYS[1], 'last_sequence') == 0 then
  return {'no_hash', ''}
end
local rank = {UNKNOWN = 0, ONLINE = 0, STALE = 1, OFFLINE = 2}
local current = redis.call('HGET', KEYS[1], 'connectivity') or ''
if (rank[current] or 0) >= rank[ARGV[3]] then
  return {'unchanged', current}
end
redis.call('HSET', KEYS[1], 'connectivity', ARGV[3], 'updated_at', ARGV[4])
return {'moved', current}
"""
_FORWARD_TARGETS = frozenset({ConnectivityState.STALE, ConnectivityState.OFFLINE})
_CONNECTIVITY_VALUES = frozenset(state.value for state in ConnectivityState)
_MAX_SCORE_MS = 2**53 - 1

ScriptCall = Callable[..., Awaitable[Any]]


class PipelinePort(Protocol):
    """The part of `redis.asyncio.client.Pipeline` the dedupe check uses."""

    def get(self, name: str) -> Any: ...

    def execute(self, raise_on_error: bool = True) -> Awaitable[list[Any]]: ...


class RedisClientPort(Protocol):
    """The part of `redis.asyncio.Redis` the store uses (injectable for unit tests)."""

    def register_script(self, script: str) -> ScriptCall: ...

    def pipeline(self, transaction: bool = True) -> PipelinePort: ...

    def zrangebyscore(
        self, name: str, min: Any, max: Any, *, withscores: bool = False
    ) -> Awaitable[Any]: ...

    def ping(self) -> Awaitable[Any]: ...

    async def aclose(self) -> None: ...


def robot_key(robot_id: str) -> str:
    if not _ROBOT_ID.fullmatch(robot_id):
        raise ValueError("robot_id does not match the RobotId pattern")
    return f"{ROBOT_KEY_PREFIX}{robot_id}"


def dedupe_key(robot_id: str, event_id: str) -> str:
    """`dedupe:v1:{robot_id}:{event_id}`, the event_id lower-cased (one key per UUID value)."""
    if not _ROBOT_ID.fullmatch(robot_id):
        raise ValueError("robot_id does not match the RobotId pattern")
    if not _UUID.fullmatch(event_id):
        raise ValueError("event_id does not match the Uuid pattern")
    return f"{DEDUPE_KEY_PREFIX}{robot_id}:{event_id.lower()}"


def script_arguments(
    update: LiveUpdate, event_id: str, dedupe_ttl_s: int
) -> tuple[list[str], list[str]]:
    """KEYS and ARGV of the Lua script for one update and the event it comes from."""
    if dedupe_ttl_s < 1:
        raise ValueError("the dedupe TTL must be at least 1 second")
    sequence = str(update.sequence)
    if not _CANONICAL_SEQUENCE.fullmatch(sequence):
        raise ValueError("sequence must be a non-negative integer")
    if not 0 <= update.boot_epoch <= MAX_BOOT_EPOCH:
        raise ValueError("boot_epoch must be an integer from 0 to 2^53 - 1")
    for name in _SCRIPT_FIELDS:
        if name in update.set_fields or name in update.delete_fields:
            raise ValueError(f"{name} is written by the script itself, from the guarded value")
    overlap = set(update.set_fields) & set(update.delete_fields)
    if overlap:
        raise ValueError(f"fields both set and deleted: {sorted(overlap)}")
    keys = [robot_key(update.robot_id), LAST_SEEN_KEY, dedupe_key(update.robot_id, event_id)]
    score = "" if update.last_seen_score_ms is None else str(update.last_seen_score_ms)
    pairs: list[str] = []
    for name, value in update.set_fields.items():
        pairs.extend((name, value))
    args = [
        sequence,
        str(update.boot_epoch),
        update.robot_id,
        score,
        str(len(update.set_fields)),
        str(dedupe_ttl_s),
        event_digest(update),
        *pairs,
    ]
    args.extend(update.delete_fields)
    return keys, args


def create_redis_client(
    url: str,
    password: str | None,
    *,
    socket_timeout_s: float = 5.0,
) -> "Redis":
    """A client with redis-py retries off. The password is passed apart from the URL, so the URL
    (logged at startup) never carries it."""
    return Redis.from_url(
        url,
        password=password,
        decode_responses=True,
        socket_timeout=socket_timeout_s,
        socket_connect_timeout=socket_timeout_s,
        retry=Retry(NoBackoff(), 0),
    )


class RedisLiveStateStore:
    def __init__(
        self, client: RedisClientPort, *, dedupe_ttl_s: int = DEFAULT_DEDUPE_TTL_S
    ) -> None:
        if dedupe_ttl_s < 1:
            raise ValueError("the dedupe TTL must be at least 1 second")
        self._client = client
        self._script = client.register_script(APPLY_UPDATE_LUA)
        self._connectivity_script = client.register_script(SET_CONNECTIVITY_LUA)
        self._dedupe_ttl_s = dedupe_ttl_s

    async def check(self) -> None:
        """Fail fast at startup if Redis is unreachable or refuses the credentials."""
        try:
            await self._client.ping()
        except RedisError as error:
            raise StoreUnavailableError(f"Redis ping failed: {type(error).__name__}") from error

    async def stored_digests(self, marks: Sequence[MarkKey]) -> list[str | None]:
        """One pipelined GET per (robot_id, event_id) (reads only, one round trip): the stored
        digest, or None. A WRONGTYPE reply concerns its key alone and reads as None ("not done"),
        so the script refuses that record later (DLQ). A transient error is retryable; any
        other refusal (NOPERM) is fatal for the whole check."""
        if not marks:
            return []
        keys = [dedupe_key(robot_id, event_id) for robot_id, event_id in marks]
        pipe = self._client.pipeline(transaction=False)
        for key in keys:
            pipe.get(key)
        try:
            replies = await pipe.execute(raise_on_error=False)
        except RedisError as error:  # connection, timeout, busy loading
            raise StoreUnavailableError(f"{type(error).__name__}: {error}") from error
        return [_stored_digest(reply) for reply in replies]

    async def apply(self, update: LiveUpdate, event_id: str) -> WriteResult:
        keys, args = script_arguments(update, event_id, self._dedupe_ttl_s)
        try:
            result = await self._script(keys=keys, args=args)
        except ResponseError as error:
            raise classify_error(error) from error
        except RedisError as error:  # connection, timeout, busy loading
            raise StoreUnavailableError(f"{type(error).__name__}: {error}") from error
        return _verdict(result, update.occurred_at_ms)

    async def silent_robots(self, max_last_seen_ms: int) -> list[tuple[str, int]]:
        """The liveness monitor's read (H5): `ZRANGEBYSCORE live:v1:last_seen -inf <bound>
        WITHSCORES`, as (robot_id, score in whole epoch ms). A member or a score this worker never
        writes (not a RobotId, not a whole non-negative number) is skipped, never judged."""
        try:
            replies = await self._client.zrangebyscore(
                LAST_SEEN_KEY, "-inf", max_last_seen_ms, withscores=True
            )
        except ResponseError as error:
            raise classify_error(error) from error
        except RedisError as error:  # connection, timeout
            raise StoreUnavailableError(f"{type(error).__name__}: {error}") from error
        robots: list[tuple[str, int]] = []
        for member, score in replies:
            score_ms = _score_ms(score)
            if isinstance(member, str) and _ROBOT_ID.fullmatch(member) and score_ms is not None:
                robots.append((member, score_ms))
        return robots

    async def set_connectivity(
        self,
        robot_id: str,
        last_seen_ms: int,
        target: ConnectivityState,
        updated_at: datetime,
    ) -> ConnectivityChange:
        """The liveness compare-and-set (H5, SET_CONNECTIVITY_LUA): forward only, to STALE or
        OFFLINE; ONLINE stays the heartbeat script's job. Errors use `classify_error`."""
        if target not in _FORWARD_TARGETS:
            raise ValueError("the monitor only moves connectivity to STALE or OFFLINE")
        if not 0 <= last_seen_ms <= _MAX_SCORE_MS:
            raise ValueError("last_seen_ms must be a whole epoch-millisecond score")
        keys = [robot_key(robot_id), LAST_SEEN_KEY]
        args = [robot_id, str(last_seen_ms), target.value, format_timestamp(updated_at)]
        try:
            result = await self._connectivity_script(keys=keys, args=args)
        except ResponseError as error:
            raise classify_error(error) from error
        except RedisError as error:  # connection, timeout
            raise StoreUnavailableError(f"{type(error).__name__}: {error}") from error
        return _connectivity_change(result)

    async def close(self) -> None:
        await self._client.aclose()


def error_code(error: ResponseError) -> str:
    """The leading error code of a Redis error reply, or `ERR` when it has none: the only part of
    the reply that is safe to copy into a DLQ header."""
    words = str(error).split(maxsplit=1)
    return words[0] if words and _ERROR_CODE.fullmatch(words[0]) else "ERR"


def classify_error(
    error: ResponseError,
) -> StoreUnavailableError | StoreRejectedError | StoreFatalError:
    """Map an error reply of the live write (see the module docstring). Only WRONGTYPE is the
    record's fault; the messages carry the class and code, never the reply (it names keys)."""
    code = error_code(error)
    label = f"{type(error).__name__} {code}"
    if isinstance(error, _TRANSIENT_CLASSES) or code in _TRANSIENT_CODES:
        return StoreUnavailableError(f"{label}: the server cannot serve right now")
    if code == "WRONGTYPE":
        return StoreRejectedError(f"{type(error).__name__}: {error}", reason=code)
    if isinstance(error, NoPermissionError) or code == "NOPERM":
        return StoreFatalError(f"{label}: the worker's Redis user lacks a right")
    return StoreFatalError(f"{label}: unexpected error reply (a script or worker bug?)")


def _stored_digest(reply: Any) -> str | None:
    if isinstance(reply, ResponseError):
        classified = classify_error(reply)
        if isinstance(classified, StoreRejectedError):
            return None  # WRONGTYPE: not done; the script refuses this record (DLQ)
        if isinstance(classified, StoreFatalError):
            raise StoreFatalError(f"dedupe check refused: {classified}")
        raise classified
    if isinstance(reply, Exception):
        raise StoreUnavailableError(f"{type(reply).__name__}: {reply}")
    if reply is None:
        return None
    if not isinstance(reply, str) or not _DIGEST.fullmatch(reply):
        # A mark this worker did not write (garbage): no match, so the record is processed (at
        # worst a duplicate document), never skipped.
        return None
    return reply


def _score_ms(score: Any) -> int | None:
    """A ZSET score as whole epoch milliseconds, or None for one this worker never writes."""
    if isinstance(score, bool) or not isinstance(score, int | float):
        return None
    if not math.isfinite(score) or score != int(score) or not 0 <= score <= _MAX_SCORE_MS:
        return None
    return int(score)


def _connectivity_change(result: Any) -> ConnectivityChange:
    """Map the compare-and-set script's {verdict, previous connectivity} reply. A previous value
    outside the contract (written by someone else; the script ranks it as ONLINE) is reported as
    "" (unknown), never echoed: it is only logged, and it is not this worker's value."""
    if isinstance(result, list | tuple) and len(result) == 2:
        verdict, previous = result
        if isinstance(previous, str):
            known = previous if previous in _CONNECTIVITY_VALUES else ""
            for candidate in ConnectivityResult:
                if verdict == candidate.value:
                    return ConnectivityChange(candidate, known)
    raise StoreRejectedError("unexpected connectivity script reply", reason="unexpected_reply")


def _verdict(result: Any, occurred_at_ms: int) -> WriteResult:
    """Map the script's {verdict, stored last_seen_at} reply to a WriteResult."""
    if not isinstance(result, list | tuple) or len(result) != 2:
        raise StoreRejectedError(
            f"unexpected script reply: {type(result).__name__}", reason="unexpected_reply"
        )
    verdict, stored_last_seen_at = result
    if verdict == "applied":
        return WriteResult.APPLIED
    if verdict == "new_epoch":
        return WriteResult.APPLIED_NEW_EPOCH
    if verdict == "old_epoch":
        return WriteResult.STALE_OLD_EPOCH
    if verdict == "stale":
        return _stale_result(stored_last_seen_at, occurred_at_ms)
    raise StoreRejectedError("unexpected script verdict", reason="unexpected_reply")


def _stale_result(stored_last_seen_at: Any, occurred_at_ms: int) -> WriteResult:
    """STALE_NEWER_EVENT_TIME when the refused event is newer than the stored last_seen_at."""
    if not isinstance(stored_last_seen_at, str) or not stored_last_seen_at:
        return WriteResult.STALE
    try:
        stored_ms = epoch_ms(stored_last_seen_at)
    except ValueError:
        return WriteResult.STALE
    return WriteResult.STALE_NEWER_EVENT_TIME if occurred_at_ms > stored_ms else WriteResult.STALE

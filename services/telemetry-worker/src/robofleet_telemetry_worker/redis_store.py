"""Redis adapter of LiveStateStore: one Lua script per update (ADR-0007: the worker is the single
writer of `live:v1:*`).

The script makes the sequence guard atomic. In order:
1. It checks the key types (hash or none, sorted set or none) and errors out BEFORE any write, so a
   wrong-type key can never leave a half-applied update.
2. It reads `last_sequence` and stops unless the field is missing or the incoming sequence is
   greater. On a stale update it returns the stored `last_seen_at` (or "") instead of 1, so the
   caller can spot a producer counter reset (stale sequence, newer event time).
3. For a heartbeat, `ZADD GT` the robot's score in `live:v1:last_seen` (GT: never moves back).
   It runs before the hash writes, so the only command that can fail on input comes first.
4. HSET `last_sequence` (from ARGV[1], the very value just compared) plus the set fields, then HDEL
   the deleted ones.

Sequences are compared as canonical decimal strings (no sign, no leading zero): longer is greater,
then byte by byte with `string.byte` (locale-proof, unlike Lua's `<` on strings, which uses
strcoll). That stays exact for any integer, where Lua numbers (doubles) lose precision past 2^53.

Retries and errors: redis-py's own retry is switched off (`Retry(NoBackoff(), 0)`), so the worker's
bounded backoff is the only retry layer.
- Connection errors, timeouts, `READONLY` (replica failover) and `OOM` are transient:
  `StoreUnavailableError`, retried.
- Any other server error (`WRONGTYPE`, a script error) is deterministic: `StoreRejectedError`,
  which the worker treats as a poison record.
A lost reply after a successful write is harmless: the retry finds the sequence stored, "stale".

Single Redis node only: the two keys do not share a hash slot, so this script would need hash tags
before any move to Redis Cluster.
"""

import re
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import OutOfMemoryError, ReadOnlyError, RedisError, ResponseError

from .application import StoreRejectedError, StoreUnavailableError, WriteResult
from .domain import LiveUpdate, epoch_ms

ROBOT_KEY_PREFIX = "live:v1:robot:"
LAST_SEEN_KEY = "live:v1:last_seen"
# Same pattern as common.v1 RobotId: checked again here, before a key is built from it.
_ROBOT_ID = re.compile(r"^rbt-[a-z0-9-]{1,40}$")
_CANONICAL_SEQUENCE = re.compile(r"^(0|[1-9][0-9]*)$")

# KEYS[1] live:v1:robot:{robot_id}   KEYS[2] live:v1:last_seen
# ARGV[1] sequence   ARGV[2] robot_id   ARGV[3] last_seen score in epoch ms ("" = not a heartbeat)
# ARGV[4] n = number of fields to set   ARGV[5 .. 4+2n] field, value pairs   then: fields to delete
APPLY_UPDATE_LUA = """
local robot_type = redis.call('TYPE', KEYS[1])['ok']
if robot_type ~= 'hash' and robot_type ~= 'none' then
  return redis.error_reply('WRONGTYPE ' .. KEYS[1] .. ' holds a ' .. robot_type .. ', not a hash')
end
local heartbeat = ARGV[3] ~= ''
if heartbeat then
  local seen_type = redis.call('TYPE', KEYS[2])['ok']
  if seen_type ~= 'zset' and seen_type ~= 'none' then
    return redis.error_reply('WRONGTYPE ' .. KEYS[2] .. ' holds a ' .. seen_type .. ', not a zset')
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

local stored = redis.call('HGET', KEYS[1], 'last_sequence')
if stored and not greater(ARGV[1], stored) then
  return redis.call('HGET', KEYS[1], 'last_seen_at') or ''
end
if heartbeat then
  redis.call('ZADD', KEYS[2], 'GT', ARGV[3], ARGV[2])
end
local n = tonumber(ARGV[4])
local fields = {'last_sequence', ARGV[1]}
for i = 5, 4 + 2 * n do
  fields[#fields + 1] = ARGV[i]
end
redis.call('HSET', KEYS[1], unpack(fields))
local first_delete = 5 + 2 * n
if #ARGV >= first_delete then
  redis.call('HDEL', KEYS[1], unpack(ARGV, first_delete))
end
return 1
"""

ScriptCall = Callable[..., Awaitable[Any]]


class RedisClientPort(Protocol):
    """The part of `redis.asyncio.Redis` the store uses (injectable for unit tests)."""

    def register_script(self, script: str) -> ScriptCall: ...

    def ping(self) -> Awaitable[Any]: ...

    async def aclose(self) -> None: ...


def robot_key(robot_id: str) -> str:
    if not _ROBOT_ID.fullmatch(robot_id):
        raise ValueError("robot_id does not match the RobotId pattern")
    return f"{ROBOT_KEY_PREFIX}{robot_id}"


def script_arguments(update: LiveUpdate) -> tuple[list[str], list[str]]:
    """KEYS and ARGV of the Lua script for one update."""
    sequence = str(update.sequence)
    if not _CANONICAL_SEQUENCE.fullmatch(sequence):
        raise ValueError("sequence must be a non-negative integer")
    if "last_sequence" in update.set_fields or "last_sequence" in update.delete_fields:
        raise ValueError("last_sequence is written by the script itself, from the sequence")
    overlap = set(update.set_fields) & set(update.delete_fields)
    if overlap:
        raise ValueError(f"fields both set and deleted: {sorted(overlap)}")
    keys = [robot_key(update.robot_id), LAST_SEEN_KEY]
    score = "" if update.last_seen_score_ms is None else str(update.last_seen_score_ms)
    pairs: list[str] = []
    for name, value in update.set_fields.items():
        pairs.extend((name, value))
    args = [sequence, update.robot_id, score, str(len(update.set_fields)), *pairs]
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
    def __init__(self, client: RedisClientPort) -> None:
        self._client = client
        self._script = client.register_script(APPLY_UPDATE_LUA)

    async def check(self) -> None:
        """Fail fast at startup if Redis is unreachable or refuses the credentials."""
        try:
            await self._client.ping()
        except RedisError as error:
            raise StoreUnavailableError(f"Redis ping failed: {type(error).__name__}") from error

    async def apply(self, update: LiveUpdate) -> WriteResult:
        keys, args = script_arguments(update)
        try:
            result = await self._script(keys=keys, args=args)
        except (ReadOnlyError, OutOfMemoryError) as error:  # ResponseError subclasses, transient
            raise StoreUnavailableError(f"{type(error).__name__}: {error}") from error
        except ResponseError as error:  # WRONGTYPE, script error: a retry cannot fix it
            raise StoreRejectedError(f"{type(error).__name__}: {error}") from error
        except RedisError as error:  # connection, timeout, busy loading
            raise StoreUnavailableError(f"{type(error).__name__}: {error}") from error
        if result == 1:
            return WriteResult.APPLIED
        return _stale_result(result, update.occurred_at_ms)

    async def close(self) -> None:
        await self._client.aclose()


def _stale_result(stored_last_seen_at: Any, occurred_at_ms: int) -> WriteResult:
    """STALE_NEWER_EVENT_TIME when the refused event is newer than the stored last_seen_at."""
    if not isinstance(stored_last_seen_at, str) or not stored_last_seen_at:
        return WriteResult.STALE
    try:
        stored_ms = epoch_ms(stored_last_seen_at)
    except ValueError:
        return WriteResult.STALE
    return WriteResult.STALE_NEWER_EVENT_TIME if occurred_at_ms > stored_ms else WriteResult.STALE

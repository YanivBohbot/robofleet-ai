"""Redis adapter of LiveStateStore: one Lua script per update (ADR-0007: the worker is the single
writer of `live:v1:*`).

The script makes the (boot_epoch, sequence) guard atomic (ADR-0018). In order:
1. It checks the key types (hash or none; for a heartbeat, sorted set or none) and errors out
   BEFORE any write, so a wrong-type key can never leave a half-applied update.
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

The reply is a two-item array: {verdict, stored last_seen_at or ""}.

Sequences and boot epochs are compared as canonical decimal strings (no sign, no leading zero):
longer is greater, then byte by byte with `string.byte` (locale-proof, unlike Lua's `<` on
strings, which uses strcoll). That stays exact for any integer, where Lua numbers (doubles) lose
precision past 2^53.

Retries and errors: redis-py's own retry is switched off (`Retry(NoBackoff(), 0)`), so the worker's
bounded backoff is the only retry layer.
- Connection errors, timeouts, `READONLY` (replica failover) and `OOM` are transient:
  `StoreUnavailableError`, retried.
- Any other server error (`WRONGTYPE`, a script error) or a reply outside the protocol is
  deterministic: `StoreRejectedError`, which the worker treats as a poison record.
A lost reply after a successful write is harmless: the retry finds the pair stored, "stale".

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
MAX_BOOT_EPOCH = 2**53 - 1  # the contract's maximum (exact in every language)
_SCRIPT_FIELDS = ("last_sequence", "last_boot_epoch")  # written by the script, from ARGV

# KEYS[1] live:v1:robot:{robot_id}   KEYS[2] live:v1:last_seen
# ARGV[1] sequence   ARGV[2] boot_epoch ("0" when the event has none)   ARGV[3] robot_id
# ARGV[4] last_seen score in epoch ms ("" = not a heartbeat)   ARGV[5] n = number of fields to set
# ARGV[6 .. 5+2n] field, value pairs   then: fields to delete
APPLY_UPDATE_LUA = """
local robot_type = redis.call('TYPE', KEYS[1])['ok']
if robot_type ~= 'hash' and robot_type ~= 'none' then
  return redis.error_reply('WRONGTYPE ' .. KEYS[1] .. ' holds a ' .. robot_type .. ', not a hash')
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
    return {'old_epoch', redis.call('HGET', KEYS[1], 'last_seen_at') or ''}
  elseif not greater(ARGV[1], stored) then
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
for i = 6, 5 + 2 * n do
  fields[#fields + 1] = ARGV[i]
end
redis.call('HSET', KEYS[1], unpack(fields))
local first_delete = 6 + 2 * n
if #ARGV >= first_delete then
  redis.call('HDEL', KEYS[1], unpack(ARGV, first_delete))
end
return {verdict, ''}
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
    if not 0 <= update.boot_epoch <= MAX_BOOT_EPOCH:
        raise ValueError("boot_epoch must be an integer from 0 to 2^53 - 1")
    for name in _SCRIPT_FIELDS:
        if name in update.set_fields or name in update.delete_fields:
            raise ValueError(f"{name} is written by the script itself, from the guarded value")
    overlap = set(update.set_fields) & set(update.delete_fields)
    if overlap:
        raise ValueError(f"fields both set and deleted: {sorted(overlap)}")
    keys = [robot_key(update.robot_id), LAST_SEEN_KEY]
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
        return _verdict(result, update.occurred_at_ms)

    async def close(self) -> None:
        await self._client.aclose()


def _verdict(result: Any, occurred_at_ms: int) -> WriteResult:
    """Map the script's {verdict, stored last_seen_at} reply to a WriteResult."""
    if not isinstance(result, list | tuple) or len(result) != 2:
        raise StoreRejectedError(f"unexpected script reply: {type(result).__name__}")
    verdict, stored_last_seen_at = result
    if verdict == "applied":
        return WriteResult.APPLIED
    if verdict == "new_epoch":
        return WriteResult.APPLIED_NEW_EPOCH
    if verdict == "old_epoch":
        return WriteResult.STALE_OLD_EPOCH
    if verdict == "stale":
        return _stale_result(stored_last_seen_at, occurred_at_ms)
    raise StoreRejectedError("unexpected script verdict")


def _stale_result(stored_last_seen_at: Any, occurred_at_ms: int) -> WriteResult:
    """STALE_NEWER_EVENT_TIME when the refused event is newer than the stored last_seen_at."""
    if not isinstance(stored_last_seen_at, str) or not stored_last_seen_at:
        return WriteResult.STALE
    try:
        stored_ms = epoch_ms(stored_last_seen_at)
    except ValueError:
        return WriteResult.STALE
    return WriteResult.STALE_NEWER_EVENT_TIME if occurred_at_ms > stored_ms else WriteResult.STALE

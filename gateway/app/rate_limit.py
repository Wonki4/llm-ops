"""Counts requests and tokens per model in Redis, for every gateway replica together.

One Lua script checks all limits of a call before it adds to any, so a refused request adds
to nothing. Tokens are reserved from an estimate and corrected when the response ends.
Scripts of simultaneous calls share a round trip.

Counters run per clock minute of the Redis server. Redis cannot block a request: without it
requests go through and the log says so.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from time import monotonic

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import NoScriptError, RedisError

from app.batch import Batch
from app.config import settings
from app.limit_rules import Limit

logger = logging.getLogger(__name__)

_REDIS_PAUSE = 1.0  # pause after a Redis failure, so an outage does not slow every request down
_SCRIPTS_AT_ONCE = 200


@dataclass(frozen=True)
class Reservation:
    minute: int
    reserved: Mapping[Limit, int]


@dataclass(frozen=True)
class Refusal:
    limit: Limit
    dimension: str  # rpm | tpm
    retry_after: int


def is_enabled() -> bool:
    return bool(settings.redis_url and settings.backend_base_url and settings.backend_api_key)


# KEYS: one counter per limit, without the minute. ARGV: rpm, tpm, requests and tokens
# per limit, -1 for no limit. Returns {1, minute} or {0, index, dimension, seconds left}.
# A counter is of no use after its minute. The few seconds more are for a clock that is set back.
_ACQUIRE = """
local now = tonumber(redis.call('TIME')[1])
local minute, left = math.floor(now / 60), 60 - now % 60
local new = {}
for i, base in ipairs(KEYS) do
  local a = (i - 1) * 4
  local rpm, tpm = tonumber(ARGV[a + 1]), tonumber(ARGV[a + 2])
  local used = redis.call('HMGET', base .. ':' .. minute, 'r', 't')
  if rpm >= 0 and (tonumber(used[1]) or 0) + tonumber(ARGV[a + 3]) > rpm then
    return {0, i, 'rpm', left}
  end
  if tpm >= 0 and (tonumber(used[2]) or 0) + tonumber(ARGV[a + 4]) > tpm then
    return {0, i, 'tpm', left}
  end
  new[i] = not (used[1] or used[2])
end
for i, base in ipairs(KEYS) do
  local a = (i - 1) * 4
  local key = base .. ':' .. minute
  if tonumber(ARGV[a + 1]) >= 0 then redis.call('HINCRBY', key, 'r', ARGV[a + 3]) end
  if tonumber(ARGV[a + 2]) >= 0 then redis.call('HINCRBY', key, 't', ARGV[a + 4]) end
  if new[i] then redis.call('EXPIRE', key, left + 5) end
end
return {1, minute}
"""

# KEYS as above. ARGV: the minute of the reservation, then per limit the tokens to add when
# that minute is still running and the tokens to add when it is over.
_SETTLE = """
local now = tonumber(redis.call('TIME')[1])
local minute, left = math.floor(now / 60), 60 - now % 60
local same = tostring(minute) == ARGV[1]
for i, base in ipairs(KEYS) do
  local key = base .. ':' .. minute
  local add = tonumber(ARGV[i * 2 + (same and 0 or 1)])
  local used = redis.call('HINCRBY', key, 't', add)
  if used < 0 then redis.call('HSET', key, 't', 0) end
  if used == add then redis.call('EXPIRE', key, left + 5) end
end
"""

_redis: Redis | None = None
_redis_paused_until = 0.0
_sha: dict[str, str] = {}


async def _run(script: str, limits: list[Limit], args: list[int]):
    """Run a script over the counters of ``limits``. None when Redis cannot answer."""
    if monotonic() < _redis_paused_until:
        return None
    return await _scripts.ask((script, [f"gwlimit:{x.scope}:{x.subject}:{x.model}" for x in limits], args))


async def _run_all(calls: list[tuple[str, list[str], list[int]]]) -> list:
    global _redis, _redis_paused_until
    answers = [None] * len(calls)
    try:
        if _redis is None:
            _redis = Redis.from_url(
                settings.redis_url,
                socket_connect_timeout=0.5,
                socket_timeout=1,
                decode_responses=True,
                # A pooled connection may be dead after Redis restarted. Scripts that timed
                # out may have run, so those are not tried again.
                retry=Retry(NoBackoff(), 1, supported_errors=(RedisConnectionError,)),
            )
        if not _sha:
            await _load_scripts()
        answers = await _evaluate(calls)
        lost = [i for i, answer in enumerate(answers) if isinstance(answer, NoScriptError)]
        if lost:  # Redis restarted
            await _load_scripts()
            for i, answer in zip(lost, await _evaluate([calls[i] for i in lost]), strict=True):
                answers[i] = answer
        if error := next((x for x in answers if isinstance(x, Exception)), None):
            raise error
    except (RedisError, OSError, ValueError) as e:
        _redis_paused_until = monotonic() + _REDIS_PAUSE
        logger.warning("Redis cannot count rate limits, letting requests through: %r", e)
    return [None if isinstance(x, Exception) else x for x in answers]


async def _load_scripts() -> None:
    for script in (_ACQUIRE, _SETTLE):
        _sha[script] = await _redis.script_load(script)


async def _evaluate(calls: list[tuple[str, list[str], list[int]]]) -> list:
    pipe = _redis.pipeline(transaction=False)
    for script, keys, args in calls:
        pipe.evalsha(_sha[script], len(keys), *keys, *args)
    return await pipe.execute(raise_on_error=False)


async def acquire(claims: Mapping[Limit, tuple[int, int]]) -> Reservation | Refusal | None:
    """Count the requests and reserve the tokens each limit is claimed for, all or nothing.

    None when Redis cannot answer. Tokens are reserved up to the limit itself: a request
    larger than that passes when the minute is still unused.
    """
    if not claims:
        return None
    limits = list(claims)
    reserved = {x: min(tokens, x.tpm) if x.tpm is not None else 0 for x, (_, tokens) in claims.items()}
    args = []
    for x in limits:
        args += [-1 if x.rpm is None else x.rpm, -1 if x.tpm is None else x.tpm, claims[x][0], reserved[x]]
    answer = await _run(_ACQUIRE, limits, args)
    if answer is None:
        return None
    if answer[0] == 1:
        return Reservation(minute=int(answer[1]), reserved=reserved)
    return Refusal(limit=limits[int(answer[1]) - 1], dimension=answer[2], retry_after=int(answer[3]))


async def settle(reservation: Reservation, used: Mapping[Limit, int]) -> None:
    """Replace the reserved tokens with the used ones. In a later minute they count there."""
    limits = [x for x in used if x.tpm is not None]
    if not limits:
        return
    args = [reservation.minute]
    for x in limits:
        args += [used[x] - reservation.reserved[x], used[x]]
    await _run(_SETTLE, limits, args)


def forget() -> None:
    """Start over, as in a new process."""
    global _redis, _redis_paused_until, _scripts
    _redis, _redis_paused_until = None, 0.0
    _sha.clear()
    _scripts = Batch(_run_all, _SCRIPTS_AT_ONCE)


_scripts: Batch
forget()

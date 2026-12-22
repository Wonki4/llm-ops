"""Per-model RPM and TPM limits, counted in Redis for every gateway replica together.

The backend says which limits apply to a key and a model
(``/api/external/rate-limits``). One Lua script checks all of them before it adds
to any, so a refused request adds to nothing. Tokens are reserved from an estimate
and corrected when the response ends.

Counters run per clock minute of the Redis server. Neither Redis nor the backend
can block a request: without them it goes through and the log says so.
"""

import asyncio
import hashlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from time import monotonic

import httpx
from redis.asyncio import BlockingConnectionPool, Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError

from app.config import settings

logger = logging.getLogger(__name__)

_RULES_TTL = 30.0  # seconds a changed rule needs to arrive
_RULES_MAX_AGE = 600.0  # how old rules may get while the backend cannot answer
_ASK_AGAIN = 5.0  # pause after a failed lookup
_MAX_CACHED = 10_000
_MAX_MODEL_NAME = 2066  # no name a rule could be for is longer, see MAX_CALLED_NAME in the backend
_REDIS_PAUSE = 1.0  # pause after a Redis failure, so an outage does not slow every request down

_TIMEOUT = httpx.Timeout(3.0, connect=1.0)


@dataclass(frozen=True)
class Limit:
    scope: str  # user | team_user | key | team
    subject: str
    model: str
    rpm: int | None
    tpm: int | None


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


# ─── Which limits apply ───────────────────────────────────────


@dataclass
class _Rules:
    limits: list[Limit]
    read_at: float
    ask_again_at: float


_rules: dict[tuple[str, str], _Rules] = {}
_asking: dict[tuple[str, str], asyncio.Task] = {}

# Set while the backend does not answer at all. Requests then go on with what is known, and one
# of them asks again now and then without waiting.
_backend_hangs = False
_ask_again_at = 0.0


def hash_key(key: str) -> str:
    """The form LiteLLM stores a key in. The key itself never leaves the gateway for the backend."""
    return hashlib.sha256(key.encode()).hexdigest()


async def rules_for(key: str, model: str) -> list[Limit]:
    """The limits a call with ``key`` to ``model`` has to stay within."""
    if len(model) > _MAX_MODEL_NAME:
        return []
    global _ask_again_at
    call, now = (hash_key(key), model), monotonic()
    known = _rules.get(call)
    if known is not None and now < known.ask_again_at:
        return known.limits
    if _backend_hangs and now < _ask_again_at:
        return _last_known(call, now)
    asking = _asking.get(call)
    if asking is None:
        asking = _asking[call] = asyncio.create_task(_ask(call))
        asking.add_done_callback(lambda _: _asking.pop(call, None))
    if _backend_hangs:
        _ask_again_at = now + _ASK_AGAIN
        return _last_known(call, now)
    return await asyncio.shield(asking)


def _last_known(call: tuple[str, str], now: float) -> list[Limit]:
    old = _rules.get(call)
    return old.limits if old is not None and now - old.read_at < _RULES_MAX_AGE else []


async def _ask(call: tuple[str, str]) -> list[Limit]:
    global _backend_hangs, _ask_again_at
    now = monotonic()
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, verify=settings.ssl_verify) as client:
            resp = await client.post(
                f"{settings.backend_base_url.rstrip('/')}/api/external/rate-limits",
                headers={"X-Api-Key": settings.backend_api_key},
                json={"key_hash": call[0], "model": call[1]},
            )
        _backend_hangs = False
        resp.raise_for_status()
        answer = resp.json()
        limits = [Limit(model=answer["model"], **limit) for limit in answer["limits"]]
        rules = _Rules(limits, read_at=now, ask_again_at=now + _RULES_TTL)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        if isinstance(e, httpx.TransportError):
            _backend_hangs, _ask_again_at = True, monotonic() + _ASK_AGAIN
        old = _rules.get(call)
        if old is not None and now - old.read_at < _RULES_MAX_AGE:
            logger.warning("Could not read the rate limits, using the last known ones: %r", e)
            rules = _Rules(old.limits, read_at=old.read_at, ask_again_at=now + _ASK_AGAIN)
        else:
            logger.warning("Could not read the rate limits, letting requests through: %r", e)
            rules = _Rules([], read_at=float("-inf"), ask_again_at=now + _ASK_AGAIN)
    _rules.pop(call, None)
    while len(_rules) >= _MAX_CACHED:
        del _rules[next(iter(_rules))]  # the one refreshed longest ago
    _rules[call] = rules
    return rules.limits


# ─── Counting ─────────────────────────────────────────────────

# KEYS: one counter per limit, without the minute. ARGV: rpm, tpm, requests and tokens
# per limit, -1 for no limit. Returns {1, minute} or {0, index, dimension, seconds left}.
_ACQUIRE = """
local now = tonumber(redis.call('TIME')[1])
local minute = math.floor(now / 60)
for i, base in ipairs(KEYS) do
  local a = (i - 1) * 4
  local rpm, tpm = tonumber(ARGV[a + 1]), tonumber(ARGV[a + 2])
  local used = redis.call('HMGET', base .. ':' .. minute, 'r', 't')
  if rpm >= 0 and (tonumber(used[1]) or 0) + tonumber(ARGV[a + 3]) > rpm then
    return {0, i, 'rpm', 60 - now % 60}
  end
  if tpm >= 0 and (tonumber(used[2]) or 0) + tonumber(ARGV[a + 4]) > tpm then
    return {0, i, 'tpm', 60 - now % 60}
  end
end
for i, base in ipairs(KEYS) do
  local a = (i - 1) * 4
  local key = base .. ':' .. minute
  if tonumber(ARGV[a + 1]) >= 0 then redis.call('HINCRBY', key, 'r', ARGV[a + 3]) end
  if tonumber(ARGV[a + 2]) >= 0 then redis.call('HINCRBY', key, 't', ARGV[a + 4]) end
  redis.call('EXPIRE', key, 120)
end
return {1, minute}
"""

# KEYS as above. ARGV: the minute of the reservation, then per limit the tokens to add when
# that minute is still running and the tokens to add when it is over.
_SETTLE = """
local minute = math.floor(tonumber(redis.call('TIME')[1]) / 60)
local same = tostring(minute) == ARGV[1]
for i, base in ipairs(KEYS) do
  local key = base .. ':' .. minute
  local used = redis.call('HINCRBY', key, 't', ARGV[i * 2 + (same and 0 or 1)])
  if used < 0 then redis.call('HSET', key, 't', 0) end
  redis.call('EXPIRE', key, 120)
end
"""

_redis: Redis | None = None
_redis_paused_until = 0.0


async def _run(script: str, limits: list[Limit], args: list[int]):
    """Run a script over the counters of ``limits``. None when Redis cannot answer."""
    global _redis, _redis_paused_until
    if monotonic() < _redis_paused_until:
        return None
    try:
        if _redis is None:
            _redis = Redis(
                connection_pool=BlockingConnectionPool.from_url(
                    settings.redis_url,
                    max_connections=50,
                    timeout=1,
                    socket_connect_timeout=0.5,
                    socket_timeout=1,
                    decode_responses=True,
                    # A pooled connection may be dead after Redis restarted. A script that timed
                    # out may have run, so that is not tried again.
                    retry=Retry(NoBackoff(), 1, supported_errors=(RedisConnectionError,)),
                )
            )
        keys = [f"gwlimit:{x.scope}:{x.subject}:{x.model}" for x in limits]
        return await _redis.register_script(script)(keys=keys, args=args)
    except (RedisError, OSError, ValueError) as e:
        _redis_paused_until = monotonic() + _REDIS_PAUSE
        logger.warning("Redis cannot count rate limits, letting requests through: %r", e)
        return None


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

"""Counts requests and tokens per model in Redis, for every gateway replica together.

One Lua script checks all limits and budgets of a call before it adds to any limit, so a
refused request adds to nothing. ``app.shards`` finds the Redis that has them all. Tokens are
reserved from an estimate and corrected when the response ends. Money is added by ``app.spend``.

Counters run per clock minute of the Redis server. Redis cannot block a request: without it
requests go through and the log says so.
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from time import monotonic

from app.config import settings
from app.limit_rules import Budget, Limit
from app.shards import Lane, Script, reason

logger = logging.getLogger(__name__)

_SCRIPTS_AT_ONCE = 200
_QUIET = 1.0  # seconds between two lines in the log about calls nobody counts


@dataclass(frozen=True)
class Reservation:
    minute: int
    reserved: Mapping[Limit, int]


@dataclass(frozen=True)
class Refusal:
    limit: Limit
    dimension: str  # rpm | tpm
    retry_after: int


@dataclass(frozen=True)
class Spent:
    """The money of the period is used up."""

    budget: Budget


@dataclass(frozen=True)
class Missing:
    """Redis does not hold what was spent. ``app.spend.load`` brings it there."""

    budgets: list[Budget]


def is_enabled() -> bool:
    return bool(settings.redis_url and settings.backend_base_url and settings.backend_api_key)


# KEYS: one counter per limit, without the minute, then one total per budget.
# ARGV: how many limits, and 1 to pass without the totals that are missing. Then rpm, tpm,
# requests and tokens per limit, -1 for no limit, and the money of each budget.
# Returns {1, minute}, {0, limit, dimension, seconds left}, {2, missing totals...} or {3, budget}.
# A counter is of no use after its minute. The few seconds more are for a clock that is set back.
_ACQUIRE = """
local now = tonumber(redis.call('TIME')[1])
local minute, left = math.floor(now / 60), 60 - now % 60
local limits = tonumber(ARGV[1])
if #KEYS > limits then
  local spent, missing = redis.call('MGET', unpack(KEYS, limits + 1)), {2}
  for i, amount in ipairs(spent) do
    if not amount then missing[#missing + 1] = i
    elseif tonumber(amount) >= tonumber(ARGV[2 + limits * 4 + i]) then return {3, i} end
  end
  if #missing > 1 and ARGV[2] == '0' then return missing end
end
local new = {}
for i = 1, limits do
  local a = (i - 1) * 4 + 2
  local rpm, tpm = tonumber(ARGV[a + 1]), tonumber(ARGV[a + 2])
  local used = redis.call('HMGET', KEYS[i] .. ':' .. minute, 'r', 't')
  if rpm >= 0 and (tonumber(used[1]) or 0) + tonumber(ARGV[a + 3]) > rpm then
    return {0, i, 'rpm', left}
  end
  if tpm >= 0 and (tonumber(used[2]) or 0) + tonumber(ARGV[a + 4]) > tpm then
    return {0, i, 'tpm', left}
  end
  new[i] = not (used[1] or used[2])
end
for i = 1, limits do
  local a = (i - 1) * 4 + 2
  local key = KEYS[i] .. ':' .. minute
  if tonumber(ARGV[a + 1]) >= 0 then redis.call('HINCRBY', key, 'r', ARGV[a + 3]) end
  if tonumber(ARGV[a + 2]) >= 0 then redis.call('HINCRBY', key, 't', ARGV[a + 4]) end
  if new[i] then redis.call('EXPIRE', key, left + 5) end
end
return {1, minute}
"""

# KEYS: the counters as above. ARGV: the minute of the reservation, then per limit the tokens to add when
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

def _counter(limit: Limit) -> str:
    return f"limit:{limit.scope}:{limit.subject}:{limit.model}"


def total_key(window: str, scope: str, subject: str, model: str) -> str:
    """Where Redis holds what a subject spent in a period, in nano-dollars. ``*`` is all models together."""
    return f"spent:{window}:{scope}:{subject}:{model}"


def total_of(budget: Budget) -> str:
    return total_key(budget.window.id, budget.scope, budget.subject, budget.model)


async def _run(part: int, lua: str, keys: list[str], args: list[int]):
    """Run a script together with those of other requests. None when Redis cannot answer."""
    global _next_line_at
    answer = await _scripts.ask(Script(part, lua, keys, args))
    if not isinstance(answer, Exception):
        return answer
    if monotonic() >= _next_line_at:
        _next_line_at = monotonic() + _QUIET
        logger.warning("Redis cannot count rate limits, letting requests through: %s", reason(answer))
    return None


async def acquire(
    claims: Mapping[Limit, tuple[int, int]],
    budgets: Sequence[Budget] = (),
    *,
    skip_missing: bool = False,
) -> Reservation | Refusal | Spent | Missing | None:
    """Count the requests and reserve the tokens each limit is claimed for, all or nothing.

    A budget that is reached refuses the call as well. Nothing is counted when Redis does not
    know what was spent, unless ``skip_missing`` lets the call pass without that budget.

    None when Redis cannot answer. Tokens are reserved up to the limit itself: a request
    larger than that passes when the minute is still unused.
    """
    if not claims and not budgets:
        return None
    limits = list(claims)
    reserved = {x: min(tokens, x.tpm) if x.tpm is not None else 0 for x, (_, tokens) in claims.items()}
    args = [len(limits), int(skip_missing)]
    for x in limits:
        args += [-1 if x.rpm is None else x.rpm, -1 if x.tpm is None else x.tpm, claims[x][0], reserved[x]]
    args += [b.nanos for b in budgets]
    part = (*limits, *budgets)[0].part  # all are of one team, or of one person
    answer = await _run(part, _ACQUIRE, [*map(_counter, limits), *map(total_of, budgets)], args)
    if answer is None:
        return None
    if answer[0] == 1:
        return Reservation(minute=int(answer[1]), reserved=reserved)
    if answer[0] == 2:
        return Missing([budgets[int(i) - 1] for i in answer[1:]])
    if answer[0] == 3:
        return Spent(budgets[int(answer[1]) - 1])
    return Refusal(limit=limits[int(answer[1]) - 1], dimension=answer[2], retry_after=int(answer[3]))


async def settle(reservation: Reservation, used: Mapping[Limit, int]) -> None:
    """Replace the reserved tokens with the used ones. In a later minute they count there."""
    limits = [x for x in used if x.tpm is not None]
    if not limits:
        return
    args = [reservation.minute]
    for x in limits:
        args += [used[x] - reservation.reserved[x], used[x]]
    await _run(limits[0].part, _SETTLE, [*map(_counter, limits)], args)


def forget() -> None:
    """Start over, as in a new process."""
    global _scripts, _next_line_at
    _scripts, _next_line_at = Lane(_SCRIPTS_AT_ONCE), 0.0


_scripts: Lane
_next_line_at: float
forget()

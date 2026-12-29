"""Counts requests and tokens per model in Redis, for every gateway replica together.

One Lua script checks all limits and budgets of a call before it adds to any limit, so a
refused request adds to nothing. ``app.shards`` finds the Redis that has them all. Tokens are
reserved from an estimate and corrected when the response ends. So is money, as ``app.holds``
says: here it is held, and ``app.spend`` puts what the answer cost in its place.

Counters run per clock minute of the Redis server. Redis cannot block a request: without it
requests go through and the log says so.
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from time import monotonic, time

from app import holds
from app.config import settings
from app.holds import Call, Held
from app.limit_rules import ALL_MODELS, Budget, Limit
from app.shards import Lane, Script, reason

logger = logging.getLogger(__name__)

_SCRIPTS_AT_ONCE = 200
_QUIET = 1.0  # seconds between two lines in the log about calls nobody counts
_NANO = 10**9
_MOST_MONEY = 10**15  # nano-dollars for a call. An absurd price must not break the sums


@dataclass(frozen=True)
class Reservation:
    minute: int
    reserved: Mapping[Limit, int]
    held: Held | None = None  # money, when there is a budget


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
class InUse:
    """Calls under way hold what is left of the money. Some of it will be free again when they end."""

    budget: Budget


@dataclass(frozen=True)
class Missing:
    """Redis does not hold what was spent. ``app.spend.load`` brings it there."""

    budgets: list[Budget]


def is_enabled() -> bool:
    return bool(settings.redis_url and settings.backend_base_url and settings.backend_api_key)


# KEYS: one counter per limit, without the minute. With budgets also where money is held, without the
# slot, what is usual for the key, today's and yesterday's, and then one total per budget.
# ARGV: how many limits, and 1 to pass without the totals that are missing. Then rpm, tpm,
# requests and tokens per limit, -1 for no limit. Then the money of each budget, and under which name
# it is held for each. Then the calls: the names of what is usual for each, and per call the money of
# its input at the full price, that of a token of output, the most tokens of output or -1, the share
# to begin with, the least output to expect, how often it is made, and for every budget a 1 when that
# holds it, a 2 when it may take the place of any call the budget holds, a 3 when the budget only holds what
# may take its place, or else a 0.
# Returns {1, minute, slot, money held for each budget...}, {0, limit, dimension, seconds left},
# {2, missing totals...}, {3, budget that is used up} or {4, budget that is in use}.
# A counter is of no use after its minute. The few seconds more are for a clock that is set back.
# Money that nobody lets go of is not looked at after one to two slots. It stays longer than what
# may go first when memory runs out: the counters, and what is usual.
_ACQUIRE = f"""
local now = tonumber(redis.call('TIME')[1])
local minute, left, slot = math.floor(now / 60), 60 - now % 60, math.floor(now / {holds.SLOT})
local limits = tonumber(ARGV[1])
local budgets, at = math.max(#KEYS - limits - 3, 0), 3 + limits * 4
local held, calls = KEYS[limits + 1], at + budgets * 2
if budgets > 0 then
  local spent, missing, full = redis.call('MGET', unpack(KEYS, limits + 4)), {{2}}, nil
  local new = redis.call('HMGET', held .. slot, unpack(ARGV, at + budgets, calls - 1))
  local old = redis.call('HMGET', held .. slot - 1, unpack(ARGV, at + budgets, calls - 1))
  for i, amount in ipairs(spent) do
    local money = tonumber(ARGV[at + i - 1])
    if not amount then missing[#missing + 1] = i
    elseif tonumber(amount) >= money then return {{3, i}}
    elseif not full and amount + (new[i] or 0) + (old[i] or 0) >= money then full = i end
  end
  if #missing > 1 and ARGV[2] == '0' then return missing end
  if full then return {{4, full}} end
end
local new = {{}}
for i = 1, limits do
  local a = (i - 1) * 4 + 2
  local rpm, tpm = tonumber(ARGV[a + 1]), tonumber(ARGV[a + 2])
  local used = redis.call('HMGET', KEYS[i] .. ':' .. minute, 'r', 't')
  if rpm >= 0 and (tonumber(used[1]) or 0) + tonumber(ARGV[a + 3]) > rpm then
    return {{0, i, 'rpm', left}}
  end
  if tpm >= 0 and (tonumber(used[2]) or 0) + tonumber(ARGV[a + 4]) > tpm then
    return {{0, i, 'tpm', left}}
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
local answer, count = {{1, minute, slot}}, (#ARGV - calls + 1) / 8
for i = 1, budgets do answer[3 + i] = 0 end
if budgets == 0 or count == 0 then return answer end
local usual = redis.call('HMGET', KEYS[limits + 2], unpack(ARGV, calls, calls + count - 1))
local amounts, instead = {{}}, {{}}
for i = 1, count do
  local a = calls + count + (i - 1) * 7
  local most, share, output = tonumber(ARGV[a + 2]), ARGV[a + 3], tonumber(ARGV[a + 4])
  local known = usual[i] or redis.call('HGET', KEYS[limits + 3], ARGV[calls + i - 1])
  if known then
    local paid, guessed, tokens = string.match(known, '(%d+) (%d+) (%d+)')
    share = math.min((paid + {holds.WEIGHT} * share) / (guessed + {holds.WEIGHT}), {holds.MOST_SHARE})
    output = math.max(output, tonumber(tokens))
  end
  if most >= 0 and most < output then output = most end
  amounts[i] = math.min(math.floor(ARGV[a] * share + ARGV[a + 1] * output + 0.5), {_MOST_MONEY})
  for k = 1, budgets do
    if string.byte(ARGV[a + 6], k) == 50 then instead[k] = math.max(instead[k] or 0, amounts[i]) end
  end
end
for i = 1, count do
  local a = calls + count + (i - 1) * 7
  for k = 1, budgets do
    local kind = string.byte(ARGV[a + 6], k)
    if kind == 49 or kind == 51 then
      local amount = math.max(kind == 49 and amounts[i] or 0, instead[k] or 0) * ARGV[a + 5]
      answer[3 + k] = answer[3 + k] + math.min(amount, {_MOST_MONEY})
    end
  end
end
for i = 1, budgets do
  local amount = answer[3 + i]
  if amount > 0 then redis.call('HINCRBY', held .. slot, ARGV[at + budgets + i - 1], string.format('%.0f', amount)) end
end
redis.call('EXPIRE', held .. slot, 259200)
return answer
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
    return total_key(budget.window.id, budget.scope, budget.subject, budget.counts)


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
    calls: Sequence[Call] = (),
    *,
    skip_missing: bool = False,
) -> Reservation | Refusal | Spent | InUse | Missing | None:
    """Count the requests and reserve the tokens each limit is claimed for, all or nothing.

    A budget that is reached refuses the call as well, and so does one whose rest is held for others. Otherwise
    the budgets hold what ``calls`` may cost. Whether that is still there is not asked: the last of the money could
    never be used then. Nothing is counted when Redis does not know what was spent, unless ``skip_missing`` lets the
    call pass without that budget.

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
    keys = [*map(_counter, limits)]
    if budgets:
        keys += [holds.held_key(""), *holds.usual_keys(time()), *map(total_of, budgets)]
        args += [*(b.nanos for b in budgets), *map(holds.field_of, budgets), *_of_calls(calls, budgets)]
    part = (*limits, *budgets)[0].part  # all are of one team, or of one person
    answer = await _run(part, _ACQUIRE, keys, args)
    if answer is None:
        return None
    if answer[0] == 1:
        amounts = {holds.field_of(b): int(n) for b, n in zip(budgets, answer[3:], strict=True) if int(n)}
        return Reservation(int(answer[1]), reserved, Held(int(answer[2]), amounts) if amounts else None)
    if answer[0] == 2:
        return Missing([budgets[int(i) - 1] for i in answer[1:]])
    if answer[0] == 3:
        return Spent(budgets[int(answer[1]) - 1])
    if answer[0] == 4:
        return InUse(budgets[int(answer[1]) - 1])
    return Refusal(limit=limits[int(answer[1]) - 1], dimension=answer[2], retry_after=int(answer[3]))


def _of_calls(calls: Sequence[Call], budgets: Sequence[Budget]) -> list:
    """What the script has to know of the calls. One that costs nothing needs nothing held, unless it may end at
    a model that is not free."""
    paid = [c for c in calls if any(c.price)]
    if all(c.is_called for c in paid):
        calls = paid
    args: list = [c.usual for c in calls]
    for c in calls:
        full_input, full_output = (min(rate * _NANO, _MOST_MONEY) for rate in c.price)
        args += [min(c.input * full_input, _MOST_MONEY), full_output, c.most, c.share, c.start, c.times]
        args.append("".join(_how(b, c) for b in budgets))
    return args


def _how(budget: Budget, call: Call) -> str:
    """How the budget holds the money of a call, as the script has it."""
    if budget.model != ALL_MODELS:
        return "1" if budget.model in call.models else "0"
    # All models together pay for the calls that are made, each at the dearest model it may end at. What only ends
    # at models they leave out costs them nothing.
    is_outside = all(model in budget.without for model in call.models)
    if call.is_called:
        return "3" if is_outside else "1"
    return "0" if is_outside else "2"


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

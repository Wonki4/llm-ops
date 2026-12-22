"""Adds what answers cost to Redis, where the next calls are held against it.

A cost goes to the totals of its subjects and to a list of what the portal does not know yet
(``app.ledger`` writes that down). Money stays for a month, so unlike a count it must arrive,
and only once: every gateway process sends one numbered batch at a time, sends it again until
Redis answers, and Redis passes over a number it has seen. What answers cost in the meantime
adds up here, per key and model and not per call.
"""

import asyncio
import json
import logging
import time
from itertools import islice
from uuid import uuid4

from redis.exceptions import RedisError

from app import limit_rules, rate_limit
from app.batch import Batch
from app.cost import Cost
from app.limit_rules import Budget, subjects_of
from app.rate_limit import total_key

logger = logging.getLogger(__name__)

PARTS = 64  # lists of unwritten costs, split by key

_ALL_MODELS = "*"
_COSTS_AT_ONCE = 200
_TOTALS_AT_ONCE = 1000  # the most the backend takes
_TRY_AGAIN = 1.0
_DAY = 86_400


def list_key(part: int) -> str:
    return f"gwspend:{part}"


# KEYS: the last number of this gateway, then per cost its list and its totals.
# ARGV: the number of this batch, then per cost how many totals, the field in the list, and
# money, requests and the four kinds of tokens.
# A total that is missing stays missing: starting it at this cost would forget the rest of the month.
_CHARGE = """
local number = tonumber(ARGV[1])
if tonumber(redis.call('GET', KEYS[1]) or 0) >= number then return 0 end
redis.call('SET', KEYS[1], ARGV[1], 'EX', 86400)
local k, a = 2, 2
while k <= #KEYS do
  local totals, sums = tonumber(ARGV[a]), {}
  local before = redis.call('HGET', KEYS[k], ARGV[a + 1]) or '0 0 0 0 0 0'
  for x in string.gmatch(before, '%d+') do sums[#sums + 1] = tonumber(x) end
  for i = 1, 6 do sums[i] = string.format('%.0f', sums[i] + tonumber(ARGV[a + 1 + i])) end
  redis.call('HSET', KEYS[k], ARGV[a + 1], table.concat(sums, ' '))
  for i, x in ipairs(redis.call('MGET', unpack(KEYS, k + 1, k + totals))) do
    if x then redis.call('INCRBY', KEYS[k + i], ARGV[a + 2]) end
  end
  k, a = k + 1 + totals, a + 8
end
return 1
"""

# KEYS: totals. ARGV: seconds they stay, then the money of each. One that is there already is newer.
_START = """
for i, key in ipairs(KEYS) do redis.call('SET', key, ARGV[i + 1], 'NX', 'EX', ARGV[1]) end
"""


# ─── Adding costs ─────────────────────────────────────────────


class _Unsent:
    """What one key spent on one deployment since the last batch."""

    __slots__ = ("keys", "numbers", "waiting")

    def __init__(self, keys: list[str]):
        self.keys = keys
        self.numbers = [0] * 6
        self.waiting: list[asyncio.Future] = []

    def release(self) -> None:
        for answer in self.waiting:
            if not answer.done():  # its caller may have left
                answer.set_result(None)
        self.waiting.clear()


_unsent: dict[str, _Unsent] = {}  # by field in the list
_sending: asyncio.Task | None = None
_gateway = ""
_number = 0
_redis_is_away = False


def charge(key_hash: str, owner: tuple[str, str] | None, cost: Cost, month: str) -> asyncio.Future[None]:
    """Add a cost. The answer comes when the next call will be held against it, or when Redis is away."""
    global _sending
    model = cost.model.encode("utf-8", "ignore").decode()  # JSON may hold what Redis cannot take
    user, team = owner or (None, None)
    field = json.dumps([month, key_hash, user, team, model, cost.deployment], separators=(",", ":"))
    if (unsent := _unsent.get(field)) is None:
        totals = [total_key(month, *s, m) for s in subjects_of(key_hash, owner) for m in (model, _ALL_MODELS)]
        unsent = _unsent[field] = _Unsent([list_key(int(key_hash[:4], 16) % PARTS), *totals])
    for i, number in enumerate((cost.nanos, 1, *cost.tokens)):
        unsent.numbers[i] += number
    answer = asyncio.get_running_loop().create_future()
    if _redis_is_away:
        answer.set_result(None)
    else:
        unsent.waiting.append(answer)
    if _sending is None:
        _sending = asyncio.create_task(_send_all())
    return answer


async def _send_all() -> None:
    global _sending, _number
    try:
        while _unsent:
            batch = {field: _unsent.pop(field) for field in list(islice(_unsent, _COSTS_AT_ONCE))}
            _number += 1
            keys, args = [f"gwcharged:{_gateway}"], [_number]
            for field, unsent in batch.items():
                keys += unsent.keys
                args += [len(unsent.keys) - 1, field, *unsent.numbers]
            await _deliver((_CHARGE, keys, args), list(batch.values()))
    finally:
        _sending = None


async def _deliver(call: rate_limit.Script, batch: list[_Unsent]) -> None:
    global _redis_is_away
    while True:
        try:
            await rate_limit.run([call])
            break
        except (RedisError, OSError) as e:
            if not _redis_is_away:
                logger.warning("Redis does not take what was spent, keeping it until it does: %r", e)
            _redis_is_away = True
            for unsent in (*batch, *_unsent.values()):
                unsent.release()
            await asyncio.sleep(_TRY_AGAIN)
        except Exception:
            logger.exception("%d costs could not be added and are lost", len(batch))
            break
    _redis_is_away = False
    for unsent in batch:
        unsent.release()


async def close(seconds: float = 5) -> None:
    """Send what is left before the gateway stops."""
    if _sending is None:
        return
    task = _sending
    await asyncio.wait({task}, timeout=seconds)
    if not task.done():
        logger.error("Redis did not come back. What was spent since is lost")
        task.cancel()


# ─── Starting totals ──────────────────────────────────────────


async def load(month: str, budgets: list[Budget]) -> None:
    """Bring what was spent from the portal to Redis, where it is missing. Without either nothing happens."""
    await asyncio.gather(*(_totals.ask((month, budget)) for budget in budgets))


async def _start_totals(asked: list[tuple[str, Budget]]) -> list[None]:
    of_month: dict[str, dict[str, Budget]] = {}
    for month, b in asked:
        of_month.setdefault(month, {})[total_key(month, b.scope, b.subject, b.model)] = b
    for month, budgets in of_month.items():
        fields = ("team_id", "user_id", "key_hash")
        totals = [
            {"scope": b.scope, "model": b.model} | dict(zip(fields, b.who, strict=True)) for b in budgets.values()
        ]

        def read(answer: dict, count: int = len(totals)) -> list[int]:
            nanos = [int(n) for n in answer["nanos"]]
            if len(nanos) != count:
                raise ValueError("not as many totals as asked")
            return nanos

        nanos = await limit_rules.ask_backend("POST", "spend-totals", read, json={"month": month, "totals": totals})
        if nanos is None:
            continue
        rules = limit_rules.known()
        ends_at = dict(rules.months if rules else []).get(month, time.time())
        try:
            await rate_limit.run([(_START, list(budgets), [max(0, int(ends_at - time.time())) + _DAY, *nanos])])
        except (RedisError, OSError) as e:
            logger.warning("Redis cannot hold what was spent, letting requests through: %r", e)
    return [None] * len(asked)


def forget() -> None:
    """Start over, as in a new process."""
    global _sending, _gateway, _number, _redis_is_away, _totals
    _sending, _gateway, _number, _redis_is_away = None, uuid4().hex, 0, False
    _unsent.clear()
    _totals = Batch(_start_totals, _TOTALS_AT_ONCE)


_totals: Batch
forget()

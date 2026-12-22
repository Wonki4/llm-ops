"""Adds what answers cost to Redis, where the next calls are held against it.

A cost goes to the totals of its subjects and to a list of what the portal does not know yet
(``app.ledger`` writes that down). Money stays for a month, so unlike a count it must arrive,
and only once: every gateway process sends one numbered batch at a time, sends it again until
Redis answers, and Redis passes over a number it has seen. What answers cost in the meantime
adds up here, per key and model and not per call.

A total starts with what the portal knows, and the portal learns some costs later. So the
gateways go through all totals again and again and raise those the portal knows more about.
"""

import asyncio
import json
import logging
import time
from collections import defaultdict
from itertools import islice
from time import monotonic
from uuid import uuid4

from redis.exceptions import RedisError

from app import limit_rules, rate_limit
from app.batch import Batch
from app.cost import Cost
from app.limit_rules import ALL_MODELS, Budget, subjects_of
from app.rate_limit import total_key

logger = logging.getLogger(__name__)

PARTS = 64  # lists of unwritten costs, split by key

_COSTS_AT_ONCE = 200
_TOTALS_AT_ONCE = 1000  # the most the backend takes
_TRY_AGAIN = 1.0
_ASK_AGAIN = 5.0  # pause after the backend could not say what was spent
_STEP = 1.0  # seconds between two looks at up to about 1,000 totals, by all gateways together
_ROUND = 120  # seconds before they start over. The ledger needs up to two minutes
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

# The next totals to look at, for the gateway that comes first.
# KEYS: how far the round is, and the mark that somebody looked. ARGV: milliseconds between two
# looks and two rounds, and how many keys to go through.
_NEXT = """
if redis.call('EXISTS', KEYS[2]) == 1 then return {} end
local found = redis.call('SCAN', redis.call('GET', KEYS[1]) or '0', 'MATCH', 'gwspent:*', 'COUNT', ARGV[3])
redis.call('SET', KEYS[1], found[1], 'EX', 86400)
local pause = tonumber(ARGV[found[1] == '0' and 2 or 1])
if pause > 0 then redis.call('SET', KEYS[2], 1, 'PX', pause) end
return found[2]
"""

# KEYS: totals. ARGV: what the portal knows of each. Neither side ever knows too much, so the larger
# number is the better one. A total that is gone stays gone: the next call loads it.
_RAISE = """
for i, now in ipairs(redis.call('MGET', unpack(KEYS))) do
  if now and tonumber(now) < tonumber(ARGV[i]) then redis.call('SET', KEYS[i], ARGV[i], 'KEEPTTL') end
end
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
        totals = [total_key(month, *s, m) for s in subjects_of(key_hash, owner) for m in (model, ALL_MODELS)]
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

_loading: dict[str, asyncio.Future] = {}  # by key of the total
_ask_again_at = 0.0  # set while the backend cannot say what was spent. Nobody waits for it then


async def load(month: str, budgets: list[Budget]) -> None:
    """Bring what was spent from the portal to Redis, where it is missing. Without either nothing happens.

    What takes too long arrives for later calls.
    """
    if monotonic() < _ask_again_at:
        return
    answers = set()
    for b in budgets:
        key = total_key(month, b.scope, b.subject, b.model)
        if key not in _loading:  # everybody in a team needs the same ones
            _loading[key] = _totals.ask((month, key, _named(b.scope, b.model, *b.who)))
            _loading[key].add_done_callback(lambda _, key=key: _loading.pop(key, None))
        answers.add(_loading[key])
    if not _ask_again_at:
        await asyncio.wait(answers, timeout=limit_rules.PATIENCE)


async def _start_totals(asked: list[tuple[str, str, dict]]) -> list[None]:
    global _ask_again_at
    of_month: dict[str, dict[str, dict]] = defaultdict(dict)
    for month, key, total in asked:
        of_month[month][key] = total
    for month, totals in of_month.items():
        nanos = await _ask_portal(month, list(totals.values()))
        _ask_again_at = monotonic() + _ASK_AGAIN if nanos is None else 0.0
        if nanos is None:
            continue
        rules = limit_rules.known()
        ends_at = dict(rules.months if rules else []).get(month, time.time())
        try:
            await rate_limit.run([(_START, list(totals), [max(0, int(ends_at - time.time())) + _DAY, *nanos])])
        except (RedisError, OSError) as e:
            logger.warning("Redis cannot hold what was spent, letting requests through: %r", e)
    return [None] * len(asked)


def _named(scope: str, model: str, team: str = "", user: str = "", key: str = "") -> dict[str, str]:
    """A total as the portal names it."""
    return {"scope": scope, "model": model, "team_id": team, "user_id": user, "key_hash": key}


async def _ask_portal(month: str, totals: list[dict[str, str]]) -> list[int] | None:
    """What was spent, as far as it is written down. None when the backend cannot say."""

    def read(answer: dict) -> list[int]:
        nanos = [int(n) for n in answer["nanos"]]
        if len(nanos) != len(totals):
            raise ValueError("not as many totals as asked")
        return nanos

    body = {"month": month, "totals": totals}
    # Apart, because a backend that cannot add up may still know the rules and whose a key is.
    return await limit_rules.ask_backend("POST", "spend-totals", read, json=body, apart=True)


# ─── Catching up with the portal ──────────────────────────────


async def keep_up() -> None:
    """Raise totals to what the portal knows, for as long as the gateway runs.

    A total lacks what was still on its way to the portal when it was loaded: the last minute, or
    after an outage all that was spent during it. It also lacks what a key cost while nobody knew
    whose it was. The portal has both a little later.
    """
    while True:
        try:
            await catch_up()
        except (RedisError, OSError) as e:
            logger.warning("Redis does not show what was spent, trying again: %r", e)
        except Exception:
            logger.exception("Could not catch up with what was spent, trying again")
        await asyncio.sleep(_STEP)


async def catch_up() -> None:
    """Look at the next totals, unless another gateway just did."""
    keys = ["gwspent-round", "gwspent-round:turn"]
    [found] = await rate_limit.run([(_NEXT, keys, [int(_STEP * 1000), int(_ROUND * 1000), _TOTALS_AT_ONCE])])
    of_month: dict[str, dict[str, dict]] = defaultdict(dict)
    for key in found:
        month, total = _read_key(key)
        of_month[month][key] = total
    for month, totals in of_month.items():
        names = list(totals)  # Redis may show a few more than asked
        for i in range(0, len(names), _TOTALS_AT_ONCE):
            some = names[i : i + _TOTALS_AT_ONCE]
            nanos = await _ask_portal(month, [totals[key] for key in some])
            if nanos is not None:  # otherwise the next round makes up for it
                await rate_limit.run([(_RAISE, some, nanos)])


def _read_key(key: str) -> tuple[str, dict[str, str]]:
    """The month and the total a key stands for. The name of a model may have colons, ids do not."""
    _, month, scope, rest = key.split(":", 3)
    *subject, model = rest.split(":", 2 if scope == "team_user" else 1)
    parts = {"user": ["user"], "team_user": ["team", "user"], "key": ["key"], "team": ["team"]}[scope]
    return month, _named(scope, model, **dict(zip(parts, subject, strict=True)))


def forget() -> None:
    """Start over, as in a new process."""
    global _sending, _gateway, _number, _redis_is_away, _totals, _ask_again_at
    _sending, _gateway, _number, _redis_is_away, _ask_again_at = None, uuid4().hex, 0, False, 0.0
    _unsent.clear()
    _loading.clear()
    _totals = Batch(_start_totals, _TOTALS_AT_ONCE)


_totals: Batch
forget()

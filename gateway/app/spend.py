"""Adds what answers cost to Redis, where the next calls are held against it.

A cost goes to the totals of the budgets it counts for and to a list of what the portal does not
know yet (``app.ledger`` writes that down). Money stays for up to a month or longer, so unlike a
count it must arrive, and only once: every gateway process sends one numbered batch at a time, sends it again until
Redis answers, and Redis passes over a number it has seen. What answers cost in the meantime
adds up here, per key and model and not per call.

A total starts with what the portal knows, and the portal learns some costs later. So the
gateways go through all totals again and again and raise those the portal knows more about.
"""

import asyncio
import json
import logging
import time
from itertools import islice
from time import monotonic
from uuid import uuid4

from redis.exceptions import RedisError

from app import limit_rules, rate_limit
from app.batch import Batch
from app.cost import Cost
from app.limit_rules import ALL_MODELS, Budget
from app.rate_limit import total_of

logger = logging.getLogger(__name__)

PARTS = 64  # lists of unwritten costs, split by key

_COSTS_AT_ONCE = 200
_TOTALS_AT_ONCE = 1000  # the most the backend takes
_TRY_AGAIN = 1.0
_ASK_AGAIN = 5.0  # pause after the backend could not say what was spent
_STEP = 1.0  # seconds between two looks at up to about 1,000 totals, by all gateways together
_ROUND = 120  # seconds before they start over. The ledger needs up to two minutes
_LONGER = 600  # seconds a total outlives its period, because clocks differ
_BEGINNING = 60  # seconds of a period of which the portal knows next to nothing: it is told once a minute
_QUARTER = 900  # seconds. In every time zone a day starts with one, so the portal can tell the days apart


def list_key(part: int) -> str:
    return f"gwspend:{part}"


# KEYS: the last number of this gateway, then per cost its list and its totals.
# ARGV: the number of this batch, then per cost how many totals, the field in the list, and
# money, requests and the four kinds of tokens.
# A total that is missing stays missing: starting it at this cost would forget the rest of the period.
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
  for i, x in ipairs(totals > 0 and redis.call('MGET', unpack(KEYS, k + 1, k + totals)) or {}) do
    if x then redis.call('INCRBY', KEYS[k + i], ARGV[a + 2]) end
  end
  k, a = k + 1 + totals, a + 8
end
return 1
"""

# KEYS: totals. ARGV: the money of each and the seconds it stays. One that is there already is newer.
_START = """
for i, key in ipairs(KEYS) do redis.call('SET', key, ARGV[i * 2 - 1], 'NX', 'EX', ARGV[i * 2]) end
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


def charge(key_hash: str, owner: tuple[str, str] | None, cost: Cost, now: float) -> asyncio.Future[None]:
    """Add what an answer cost that ended ``now``.

    The answer comes when the next call will be held against it, or when Redis is away. A budget another
    gateway knows and this one does not yet gets its share from the portal, like all that arrives late.
    """
    global _sending
    model = cost.model.encode("utf-8", "ignore").decode()  # JSON may hold what Redis cannot take
    user, team = owner or (None, None)
    quarter = int(now // _QUARTER * _QUARTER)
    field = json.dumps([quarter, key_hash, user, team, model, cost.deployment], separators=(",", ":"))
    if (unsent := _unsent.get(field)) is None:
        rules = limit_rules.known()
        budgets = rules.budgets_of(key_hash, owner, (model, ALL_MODELS), now) if rules else []
        unsent = _unsent[field] = _Unsent([list_key(int(key_hash[:4], 16) % PARTS), *map(total_of, budgets)])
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


async def load(budgets: list[Budget]) -> None:
    """Bring what was spent from the portal to Redis, where it is missing. Without either nothing happens.

    What takes too long arrives for later calls. The portal is not asked about a period that has just begun.
    Everybody's begins at the same moment, so all calls would wait for that many questions.
    """
    now, answers = time.time(), set()
    for b in budgets:
        key, is_new = total_of(b), now - b.window.starts_at < _BEGINNING
        if not is_new and monotonic() < _ask_again_at:
            continue
        if key not in _loading:  # everybody in a team needs the same ones
            if is_new:
                _loading[key] = _new_totals.ask((key, 0, b.window.ends_at))
            else:
                _loading[key] = _totals.ask((key, _named(b.window.id, b.scope, b.model, *b.who), b.window.ends_at))
            _loading[key].add_done_callback(lambda _, key=key: _loading.pop(key, None))
        if is_new or not _ask_again_at:
            answers.add(_loading[key])
    if answers:
        await asyncio.wait(answers, timeout=limit_rules.PATIENCE)


async def _start_as_told(asked: list[tuple[str, dict, float]]) -> list[None]:
    global _ask_again_at
    nanos = await _ask_portal([total for _, total, _ in asked])
    _ask_again_at = monotonic() + _ASK_AGAIN if nanos is None else 0.0
    if nanos is not None:
        await _start([(key, spent, ends_at) for spent, (key, _, ends_at) in zip(nanos, asked, strict=True)])
    return [None] * len(asked)


async def _start(totals: list[tuple[str, int, float]]) -> list[None]:
    now = time.time()
    args = [x for _, spent, ends_at in totals for x in (spent, max(0, int(ends_at - now)) + _LONGER)]
    try:
        await rate_limit.run([(_START, [key for key, _, _ in totals], args)])
    except (RedisError, OSError) as e:
        logger.warning("Redis cannot hold what was spent, letting requests through: %r", e)
    return [None] * len(totals)


def _named(window: str, scope: str, model: str, team: str = "", user: str = "", key: str = "") -> dict[str, str]:
    """A total as the portal names it."""
    return {"window": window, "scope": scope, "model": model, "team_id": team, "user_id": user, "key_hash": key}


async def _ask_portal(totals: list[dict[str, str]]) -> list[int] | None:
    """What was spent, as far as it is written down. None when the backend cannot say."""

    def read(answer: dict) -> list[int]:
        nanos = [int(n) for n in answer["nanos"]]
        if len(nanos) != len(totals):
            raise ValueError("not as many totals as asked")
        return nanos

    # Apart, because a backend that cannot add up may still know the rules and whose a key is.
    return await limit_rules.ask_backend("POST", "spend-totals", read, json={"totals": totals}, apart=True)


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
    names = list(dict.fromkeys(found))
    for i in range(0, len(names), _TOTALS_AT_ONCE):  # Redis may show a few more than asked
        some = names[i : i + _TOTALS_AT_ONCE]
        nanos = await _ask_portal([_read_key(key) for key in some])
        if nanos is not None:  # otherwise the next round makes up for it
            await rate_limit.run([(_RAISE, some, nanos)])


def _read_key(key: str) -> dict[str, str]:
    """The total a key stands for. The name of a model may have colons, windows and ids do not."""
    _, window, scope, rest = key.split(":", 3)
    *subject, model = rest.split(":", 2 if scope == "team_user" else 1)
    parts = {"user": ["user"], "team_user": ["team", "user"], "key": ["key"], "team": ["team"]}[scope]
    return _named(window, scope, model, **dict(zip(parts, subject, strict=True)))


def forget() -> None:
    """Start over, as in a new process."""
    global _sending, _gateway, _number, _redis_is_away, _totals, _new_totals, _ask_again_at
    _sending, _gateway, _number, _redis_is_away, _ask_again_at = None, uuid4().hex, 0, False, 0.0
    _unsent.clear()
    _loading.clear()
    _totals = Batch(_start_as_told, _TOTALS_AT_ONCE)
    _new_totals = Batch(_start, _TOTALS_AT_ONCE)


_totals: Batch
_new_totals: Batch
forget()

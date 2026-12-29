"""Adds what answers cost to Redis, where the next calls are held against it.

A cost goes to the totals of the budgets it counts for and to a list of what the portal does not
know yet (``app.ledger`` writes that down). Money stays for up to a month or longer, so unlike a
count it must arrive, and only once: for each part of ``app.shards`` a gateway sends one numbered
batch at a time, sends it again until Redis answers, and Redis passes over a number it has seen.
What answers cost in the meantime adds up here, per key and model and not per call.

The same batch lets go of the money ``app.rate_limit`` held for a call, so the next call sees either that or
the cost and never both or none. It also takes what the answer taught about the next ones (``app.holds``).

A total starts with what the portal knows, and the portal learns some costs later. So the
gateways go through all totals again and again and raise those the portal knows more about.
"""

import asyncio
import json
import logging
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import replace
from itertools import islice
from time import monotonic
from uuid import uuid4

from redis.exceptions import RedisError

from app import limit_rules, shards
from app.batch import Batch
from app.cost import Cost
from app.holds import Held, Lesson, held_key, usual_keys
from app.limit_rules import ALL_MODELS, Budget, Owner, part_for
from app.rate_limit import total_key, total_of
from app.shards import ANY_PART, PARTS, Lane, Script

logger = logging.getLogger(__name__)

_COSTS_AT_ONCE = 200  # of one part
_SCRIPTS_AT_ONCE = 200
_TOTALS_AT_ONCE = 1000  # the most the backend takes
_TRY_AGAIN = 1.0
_ASK_AGAIN = 5.0  # pause after the backend could not say what was spent
_STEP = 1.0  # seconds between two looks at up to about 1,000 totals, by all gateways and at all shards together
_ROUND = 120  # seconds before they start over at a shard. The ledger needs up to two minutes
_LONGER = 600  # seconds a total outlives its period, because clocks differ
_BEGINNING = 60  # seconds of a period of which the portal knows next to nothing: it is told once a minute
_QUARTER = 900  # seconds. In every time zone a day starts with one, so the portal can tell the days apart


LIST = "spend"  # each part has one

# KEYS: the last number of this gateway, the list, where money is held, without the slot, what is usual,
# today's and yesterday's, then the totals of each cost.
# ARGV: the number of this batch, how many costs and how much held money there is. Then per cost how many
# totals, the field in the list, and money, requests and the four kinds of tokens. Then the slot, the
# name and the money of all that is let go. The rest are lessons, as ``holds.Lesson`` has them.
# A total that is missing stays missing: starting it at this cost would forget the rest of the period.
_CHARGE = """
local number = tonumber(ARGV[1])
if tonumber(redis.call('GET', KEYS[1]) or 0) >= number then return 0 end
redis.call('SET', KEYS[1], ARGV[1], 'EX', 86400)
local k, a = 6, 4
for _ = 1, tonumber(ARGV[2]) do
  local totals, sums = tonumber(ARGV[a]), {}
  local before = redis.call('HGET', KEYS[2], ARGV[a + 1]) or '0 0 0 0 0 0'
  for x in string.gmatch(before, '%d+') do sums[#sums + 1] = tonumber(x) end
  for i = 1, 6 do sums[i] = string.format('%.0f', sums[i] + tonumber(ARGV[a + 1 + i])) end
  redis.call('HSET', KEYS[2], ARGV[a + 1], table.concat(sums, ' '))
  for i, x in ipairs(totals > 0 and redis.call('MGET', unpack(KEYS, k, k + totals - 1)) or {}) do
    if x then redis.call('INCRBY', KEYS[k + i - 1], ARGV[a + 2]) end
  end
  k, a = k + totals, a + 8
end
for _ = 1, tonumber(ARGV[3]) do
  local held = KEYS[3] .. ARGV[a]
  if redis.call('HINCRBY', held, ARGV[a + 1], '-' .. ARGV[a + 2]) <= 0 then redis.call('HDEL', held, ARGV[a + 1]) end
  a = a + 3
end
if a > #ARGV then return 1 end
for i = a, #ARGV, 6 do
  local known = redis.call('HGET', KEYS[4], ARGV[i])
  if not known then
    known = redis.call('HGET', KEYS[5], ARGV[i])
    if known then redis.call('HDEL', KEYS[5], ARGV[i]) end
  end
  local keep, paid, guessed, output = ARGV[i + 1], 0, 0, ARGV[i + 5]
  if known then paid, guessed, output = string.match(known, '(%d+) (%d+) (%d+)') end
  paid, guessed, output = paid * keep + ARGV[i + 2], guessed * keep + ARGV[i + 3], output * keep + ARGV[i + 4]
  redis.call('HSET', KEYS[4], ARGV[i], string.format('%.0f %.0f %.0f', paid, guessed, output))
end
redis.call('EXPIRE', KEYS[4], 172800)
return 1
"""

# KEYS: totals. ARGV: the money of each and the seconds it stays. One that is there already is newer.
_START = """
for i, key in ipairs(KEYS) do redis.call('SET', key, ARGV[i * 2 - 1], 'NX', 'EX', ARGV[i * 2]) end
"""

# The next totals of a shard to look at, for the gateway that comes first.
# KEYS: how far the round is, and the mark that somebody looked. ARGV: milliseconds between two
# looks and two rounds, how many keys to go through, and how the totals are called.
_NEXT = """
if redis.call('EXISTS', KEYS[2]) == 1 then return {} end
local found = redis.call('SCAN', redis.call('GET', KEYS[1]) or '0', 'MATCH', ARGV[4], 'COUNT', ARGV[3])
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
    """What one key spent on one deployment since the last batch, or its calls that cost nothing, and what
    these calls let go of."""

    __slots__ = ("totals", "numbers", "held", "lessons", "waiting")

    def __init__(self, totals: list[str] | None):
        self.totals = totals  # None when nothing was spent
        self.numbers = [0] * 6
        self.held: Counter[tuple[int, str]] = Counter()  # by slot and name
        self.lessons: dict[str, Lesson] = {}  # by what they are about
        self.waiting: list[asyncio.Future] = []

    def learn(self, lesson: Lesson) -> None:
        before = self.lessons.get(lesson.usual)
        self.lessons[lesson.usual] = before.then(lesson) if before else lesson

    def release(self) -> None:
        for answer in self.waiting:
            if not answer.done():  # its caller may have left
                answer.set_result(None)
        self.waiting.clear()


class _Outbox:
    """The costs of one part on their way to Redis. The parts of a shard that is away hold up no others."""

    __slots__ = ("part", "unsent", "sending", "number", "is_away")

    def __init__(self, part: int):
        self.part = part
        self.unsent: dict[str, _Unsent] = {}  # by field in the list, or by key
        self.sending: asyncio.Task | None = None
        self.number = 0
        self.is_away = False


_gateway = ""
_outboxes: list[_Outbox] = []  # by part


def charge(
    key_hash: str,
    owner: Owner | None,
    cost: Cost | None,
    now: float,
    held: Held | None = None,
    lesson: Lesson | None = None,
) -> asyncio.Future[None]:
    """Add what an answer cost that ended ``now``, and let go of what was held for it. Without a cost only that.

    The answer comes when the next call will be held against it, or when Redis is away. A budget another
    gateway knows and this one does not yet gets its share from the portal, like all that arrives late.
    """
    box = _outboxes[part_for(key_hash, owner)]
    unsent = _spent_on(box, key_hash, owner, cost, now) if cost else box.unsent.setdefault(key_hash, _Unsent(None))
    if held:
        for whose, nanos in held.amounts.items():
            unsent.held[held.slot, whose] += nanos
    if lesson:
        unsent.learn(lesson)
    answer = asyncio.get_running_loop().create_future()
    if box.is_away:
        answer.set_result(None)
    else:
        unsent.waiting.append(answer)
    if box.sending is None:
        box.sending = asyncio.create_task(_send_all(box))
    return answer


def _spent_on(box: _Outbox, key_hash: str, owner: Owner | None, cost: Cost, now: float) -> _Unsent:
    model = cost.model.encode("utf-8", "ignore").decode()  # JSON may hold what Redis cannot take
    user, team = (owner.user, owner.team) if owner else (None, None)
    quarter = int(now // _QUARTER * _QUARTER)
    field = json.dumps([quarter, key_hash, user, team, model, cost.deployment], separators=(",", ":"))
    if (unsent := box.unsent.get(field)) is None:
        rules = limit_rules.known()
        # The totals of a key are with its owner. Without one the portal finds out whose it is, and tells.
        budgets = rules.budgets_of(key_hash, owner, (model, ALL_MODELS), now) if rules and owner else []
        unsent = box.unsent[field] = _Unsent([total for b in budgets for total in _totals_for(b, model)])
    for i, number in enumerate((cost.nanos, 1, *cost.tokens)):
        unsent.numbers[i] += number
    return unsent


def _totals_for(budget: Budget, model: str) -> Iterator[str]:
    """The totals that a cost of the model goes to. That of all models goes on beside one that leaves some out: it
    counts again as soon as they come back, and has to be right then."""
    if model not in budget.without:
        yield total_of(budget)
    if budget.without:
        yield total_of(replace(budget, without=()))


async def _send_all(box: _Outbox) -> None:
    try:
        while box.unsent:
            batch = {field: box.unsent.pop(field) for field in list(islice(box.unsent, _COSTS_AT_ONCE))}
            box.number += 1
            await _deliver(box, _script_of(box, batch), list(batch.values()))
    finally:
        box.sending = None


def _script_of(box: _Outbox, batch: dict[str, _Unsent]) -> Script:
    costs = {field: x for field, x in batch.items() if x.totals is not None}
    together = _Unsent(None)  # many of a team let go of the same sums
    for unsent in batch.values():
        together.held.update(unsent.held)
        for lesson in unsent.lessons.values():
            together.learn(lesson)
    keys = [f"charged:{_gateway}", LIST, held_key(""), *usual_keys(time.time())]
    args = [box.number, len(costs), len(together.held)]
    for field, unsent in costs.items():
        keys += unsent.totals
        args += [len(unsent.totals), field, *unsent.numbers]
    for (slot, whose), nanos in together.held.items():
        args += [slot, whose, nanos]
    for lesson in together.lessons.values():
        args += lesson
    return Script(box.part, _CHARGE, keys, args)


async def _deliver(box: _Outbox, script: Script, batch: list[_Unsent]) -> None:
    while True:
        answer = await _scripts.ask(script)
        if not isinstance(answer, Exception):
            break
        if not isinstance(answer, RedisError | OSError):
            logger.error("%d costs could not be added and are lost: %s", len(batch), shards.reason(answer))
            break
        if not any(x.is_away for x in _outboxes):
            logger.warning("Redis does not take what was spent, keeping it until it does: %s", shards.reason(answer))
        box.is_away = True
        for unsent in (*batch, *box.unsent.values()):
            unsent.release()
        await asyncio.sleep(_TRY_AGAIN)
    box.is_away = False
    for unsent in batch:
        unsent.release()


async def close(seconds: float = 5) -> None:
    """Send what is left before the gateway stops."""

    def sending() -> list[asyncio.Task]:
        return [box.sending for box in _outboxes if box.sending]

    try:
        async with asyncio.timeout(seconds):
            while tasks := sending():  # more may come while these are on their way
                await asyncio.wait(tasks)
    except TimeoutError:
        logger.error("Redis did not come back. What was spent since is lost")
        for task in sending():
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
                _loading[key] = _new_totals.ask((b.part, key, 0, b.window.ends_at))
            else:
                asked = _named(b.window.id, b.scope, b.counts, *b.who)
                _loading[key] = _totals.ask((b.part, key, asked, b.window.ends_at))
            _loading[key].add_done_callback(lambda _, key=key: _loading.pop(key, None))
        if is_new or not _ask_again_at:
            answers.add(_loading[key])
    if answers:
        await asyncio.wait(answers, timeout=limit_rules.PATIENCE)


async def _start_as_told(asked: list[tuple[int, str, dict, float]]) -> list[None]:
    global _ask_again_at
    nanos = await _ask_portal([total for _, _, total, _ in asked])
    _ask_again_at = monotonic() + _ASK_AGAIN if nanos is None else 0.0
    if nanos is not None:
        known = [(part, key, spent, end) for spent, (part, key, _, end) in zip(nanos, asked, strict=True)]
        await _start([total for total in known if total[2] is not None])
    return [None] * len(asked)


async def _start(totals: list[tuple[int, str, int, float]]) -> list[None]:
    now, scripts = time.time(), {}
    for part, key, spent, ends_at in totals:
        script = scripts.setdefault(part, Script(part, _START, [], []))
        script.keys.append(key)
        script.args.extend((spent, max(0, int(ends_at - now)) + _LONGER))
    try:
        await shards.run(list(scripts.values()))
    except (RedisError, OSError) as e:
        logger.warning("Redis cannot hold what was spent, letting requests through: %s", shards.reason(e))
    return [None] * len(totals)


def _named(window: str, scope: str, model: str, team: str = "", user: str = "", key: str = "") -> dict[str, str]:
    """A total as the portal names it."""
    return {"window": window, "scope": scope, "model": model, "team_id": team, "user_id": user, "key_hash": key}


async def _ask_portal(totals: list[dict[str, str]]) -> list[int | None] | None:
    """What was spent, as far as it is written down. None when the backend cannot say.

    One from before models could be left out of a total takes the name of such a total for a model, of which it knows
    nothing. Its 0 is no answer.
    """

    def read(answer: dict) -> list[int | None]:
        knows = answer.get("knows_left_out", False)
        asked = zip(answer["nanos"], totals, strict=True)
        return [int(n) if knows or not total["model"].startswith(f"{ALL_MODELS}[") else None for n, total in asked]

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
            logger.warning("Redis does not show what was spent, trying again: %s", shards.reason(e))
        except Exception:
            logger.exception("Could not catch up with what was spent, trying again")
        await asyncio.sleep(_STEP)


async def catch_up() -> None:
    """Look at the next totals of the next shard, unless another gateway just did."""
    global _looks
    layout = shards.layout()
    parts = layout[_looks % len(layout)]
    _looks += 1
    # Each shard has its turn. So the portal is asked as often as with a single one.
    pauses = [int(_STEP * len(layout) * 1000), int(_ROUND * 1000)]
    args = [*pauses, _TOTALS_AT_ONCE, f"{ANY_PART}{total_key('*', '*', '*', '*')}"]
    [found] = await shards.run([Script(parts[0], _NEXT, ["round", "round:turn"], args)])
    names = list(dict.fromkeys(found))
    for i in range(0, len(names), _TOTALS_AT_ONCE):  # Redis may show a few more than asked
        some = [shards.split(name) for name in names[i : i + _TOTALS_AT_ONCE]]
        nanos = await _ask_portal([_read_key(key) for _, key in some])
        if nanos is not None:  # otherwise the next round makes up for it
            scripts = {}
            for (part, key), spent in zip(some, nanos, strict=True):
                if spent is None:
                    continue
                script = scripts.setdefault(part, Script(part, _RAISE, [], []))
                script.keys.append(key)
                script.args.append(spent)
            await shards.run(list(scripts.values()))


def _read_key(key: str) -> dict[str, str]:
    """The total a key stands for. The name of a model may have colons, windows and ids do not."""
    _, window, scope, rest = key.split(":", 3)
    *subject, model = rest.split(":", 2 if scope == "team_user" else 1)
    parts = {"user": ["user"], "team_user": ["team", "user"], "key": ["key"], "team": ["team"]}[scope]
    return _named(window, scope, model, **dict(zip(parts, subject, strict=True)))


def forget() -> None:
    """Start over, as in a new process."""
    global _gateway, _outboxes, _scripts, _totals, _new_totals, _ask_again_at, _looks
    _gateway, _ask_again_at, _looks = uuid4().hex, 0.0, 0
    _outboxes = [_Outbox(part) for part in range(PARTS)]
    _loading.clear()
    _scripts = Lane(_SCRIPTS_AT_ONCE)
    _totals = Batch(_start_as_told, _TOTALS_AT_ONCE)
    _new_totals = Batch(_start, _TOTALS_AT_ONCE)


_scripts: Lane
_totals: Batch
_new_totals: Batch
_looks: int  # at the totals of a shard
forget()

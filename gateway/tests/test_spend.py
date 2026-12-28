"""Adding what answers cost to the totals in Redis, once, whatever happens on the way."""

import asyncio
import json
import time

import pytest
from limit_state import FOREVER, MONTH, PlayedBackend
from limit_state import budget as rule
from redis.exceptions import TimeoutError as RedisTimeout

from app import holds, limit_rules, rate_limit, shards, spend
from app.cost import Cost, Tokens
from app.holds import Held, Lesson
from app.limit_rules import Budget, Owner, Window, hash_key, rules_for
from app.shards import PARTS, name, part_of

AT = 1_798_000_200  # a quarter of an hour starts
HONG = Owner("HONG", "")
KEY = hash_key("sk-hong")
LIST = name(part_of("HONG"), "spend")
FIELD = json.dumps([AT, KEY, "HONG", "", "A", "a1"], separators=(",", ":"))


def cost(nanos=5, model="A", tokens=(10, 20, 30, 40)):
    return Cost(model, "a1", nanos, Tokens(*tokens))


def total(scope="user", subject="HONG", model="A", window=MONTH, whose=None):
    """The name of a total. It is with the team or the person, for a key with ``whose`` it is."""
    whose = whose or ("HONG" if scope == "key" else subject.split(":")[0])
    return name(part_of(whose), rate_limit.total_key(window, scope, subject, model))


@pytest.fixture(autouse=True)
async def everybody_has_budgets(backend, redis):
    """For model A and for all models. The gateway has read them."""
    backend.budgets = [rule(s, 10**18, model=m) for s in ("user", "team_user", "key", "team") for m in ("A", "*")]
    await rules_for("sk-hong", "A")


async def lists(redis):
    """All unwritten rows, by field."""
    found = {}
    for one in await redis.keys("*}spend"):
        found |= await redis.hgetall(one)
    return found


@pytest.fixture
def redis_fails(monkeypatch):
    """``fail(times, after=False, whose=None)``: Redis does not answer, with ``after`` although it did what was
    asked, with ``whose`` only about that team or person."""
    really, left = shards.send, {"times": 0}

    async def send(calls):
        if left["times"] <= 0:
            return await really(calls)
        left["times"] -= 1
        silent = [left["whose"] is None or call.part == part_of(left["whose"]) for call in calls]
        done = iter(await really([call for call, no in zip(calls, silent, strict=True) if left["after"] or not no]))
        answers = [next(done) if left["after"] or not no else None for no in silent]
        return [RedisTimeout("no answer") if no else x for x, no in zip(answers, silent, strict=True)]

    def fail(times, after=False, whose=None):
        left.update(times=times, after=after, whose=whose)

    monkeypatch.setattr(shards, "send", send)
    monkeypatch.setattr(spend, "_TRY_AGAIN", 0.02)
    fail.left = left
    return fail


async def test_a_cost_is_added_to_every_total_that_exists(redis):
    exists = [total(), total(model="*"), total("key", KEY)]
    await redis.mset(dict.fromkeys(exists, 100))
    await spend.charge(KEY, HONG, cost(5), AT + 7)
    await spend.charge(KEY, HONG, cost(7), AT + 7)
    assert await redis.mget(exists) == ["112"] * 3
    assert sorted(await redis.keys("*}spent:*")) == sorted(exists), "a missing total stays missing"


async def test_a_team_key_costs_its_team_and_not_the_personal_total(redis):
    team = [total("team_user", "team-x:HONG"), total("team", "team-x"), total("key", KEY, whose="team-x")]
    await redis.mset(dict.fromkeys([total(), *team], 0))
    await spend.charge(KEY, Owner("HONG", "team-x"), cost(5), AT + 7)
    assert await redis.mget([total(), *team]) == ["0", "5", "5", "5"]
    assert await redis.keys("*}spend") == [name(part_of("team-x"), "spend")]


async def test_costs_gather_in_a_list_until_they_are_written(redis):
    await spend.charge(KEY, HONG, cost(5), AT + 7)
    await spend.charge(KEY, HONG, cost(6, tokens=(1, 1, 1, 1)), AT + 7)
    assert await redis.hgetall(LIST) == {FIELD: "11 2 11 21 31 41"}
    assert await redis.ttl(LIST) == -1, "Redis may drop what has an expiry when memory runs out"


async def test_only_totals_with_a_budget_are_touched(backend, redis):
    backend.budgets = [rule("user", 50)]
    limit_rules.forget()
    await rules_for("sk-hong", "A")
    await redis.mset({total(): 0, total(model="*"): 0, total("key", KEY): 0})
    await spend.charge(KEY, HONG, cost(5), AT + 7)
    assert await redis.mget(total(), total(model="*"), total("key", KEY)) == ["5", "0", "0"]


async def test_a_cost_without_any_budget_is_written_down(backend, redis):
    backend.budgets = []
    limit_rules.forget()
    await rules_for("sk-hong", "A")
    await spend.charge(KEY, HONG, cost(5), AT + 7)
    assert await redis.hgetall(LIST) == {FIELD: "5 1 10 20 30 40"}


async def test_a_cost_goes_to_the_period_it_ended_in(backend, redis):
    morning, noon = "6h@2026-12-23T06", "6h@2026-12-23T12"
    backend.windows |= {"6h": [[morning, AT, AT + 900, ""], [noon, AT + 900, AT + 1800, ""]]}
    backend.budgets = [rule("user", 50, cycle="6h"), rule("user", 50, model="*")]
    limit_rules.forget()
    await rules_for("sk-hong", "A")
    totals = [total(window=morning), total(window=noon), total(model="*")]
    await redis.mset(dict.fromkeys(totals, 0))
    for at, nanos in ((AT, 1), (AT + 899.9, 2), (AT + 900, 4)):
        await spend.charge(KEY, HONG, cost(nanos), at)
    assert await redis.mget(totals) == ["3", "4", "7"]
    assert {json.loads(field)[0]: row.split()[0] for field, row in (await lists(redis)).items()} == {
        AT: "3",
        AT + 900: "4",
    }


async def test_the_cost_of_a_key_without_a_known_owner_is_only_written_down(redis):
    """Its totals are with its owner. They are raised once the portal knows of the cost."""
    await redis.set(total("key", KEY, whose=KEY), 0)
    await spend.charge(KEY, None, cost(7), AT + 7)
    assert await redis.get(total("key", KEY, whose=KEY)) == "0"
    unknown = json.dumps([AT, KEY, None, None, "A", "a1"], separators=(",", ":"))
    assert await redis.hgetall(name(part_of(KEY), "spend")) == {unknown: "7 1 10 20 30 40"}


async def test_large_sums_stay_exact(redis):
    await redis.set(total(), 9_000 * 10**9)
    for _ in range(3):
        await spend.charge(KEY, HONG, cost(3_000 * 10**9 + 1, tokens=(10**9, 0, 0, 0)), AT + 7)
    assert await redis.get(total()) == str(18_000 * 10**9 + 3)
    assert await redis.hget(LIST, FIELD) == f"{9_000 * 10**9 + 3} 3 {3 * 10**9} 0 0 0"


async def test_an_answer_that_got_lost_does_not_add_twice(redis, redis_fails):
    await redis.set(total(), 100)
    redis_fails(2, after=True)
    await spend.charge(KEY, HONG, cost(5), AT + 7)
    await spend.close()
    assert await redis.get(total()) == "105"
    assert await redis.hget(LIST, FIELD) == "5 1 10 20 30 40"


async def test_costs_wait_while_redis_is_away(redis, redis_fails):
    await redis.set(total(), 100)
    redis_fails(10**6)
    for _ in range(3):
        await asyncio.wait_for(spend.charge(KEY, HONG, cost(5), AT + 7), timeout=0.5)
    await asyncio.wait_for(spend.charge(hash_key("sk-other"), Owner("KIM", ""), cost(1), AT + 7), timeout=0.5)
    assert await redis.get(total()) == "100"
    redis_fails(0)
    await spend.close()
    assert await redis.get(total()) == "115"
    assert (await lists(redis))[FIELD] == "15 3 30 60 90 120" and len(await lists(redis)) == 2


async def test_costs_of_others_arrive_while_a_shard_is_away(redis, redis_fails):
    await redis.mset({total(): 0, total(subject="KIM"): 0})
    redis_fails(10**6, whose="HONG")
    assert part_of("HONG") != part_of("KIM")
    waiting = spend.charge(KEY, HONG, cost(5), AT + 7)
    await asyncio.wait_for(spend.charge(hash_key("sk-kim"), Owner("KIM", ""), cost(3), AT + 7), timeout=0.5)
    await asyncio.wait_for(waiting, timeout=0.5)
    assert await redis.mget(total(), total(subject="KIM")) == ["0", "3"]
    redis_fails(0)
    await spend.close()
    assert await redis.mget(total(), total(subject="KIM")) == ["5", "3"]


async def test_an_outage_takes_memory_per_caller_and_not_per_call(redis, redis_fails):
    redis_fails(10**6)
    for _ in range(1000):
        spend.charge(KEY, HONG, cost(1), AT + 7)
    await asyncio.sleep(0.05)
    assert sum(len(box.unsent) for box in spend._outboxes) <= 2
    redis_fails(0)
    await spend.close()
    assert (await lists(redis))[FIELD].split()[:2] == ["1000", "1000"]


async def test_1000_costs_at_once_are_all_there(redis):
    keys = [hash_key(f"sk-{i}") for i in range(1000)]
    await redis.set(total("team", "team-x"), 0)
    await asyncio.gather(*(spend.charge(k, Owner(f"user-{i}", "team-x"), cost(i), AT + 7) for i, k in enumerate(keys)))
    assert await redis.get(total("team", "team-x")) == str(sum(range(1000)))
    assert len(await lists(redis)) == 1000 and len(await redis.keys("*}spend")) == 1
    await asyncio.gather(*(spend.charge(k, Owner(f"user-{i}", ""), cost(i), AT + 7) for i, k in enumerate(keys)))
    assert len(await lists(redis)) == 2000 and len(await redis.keys("*}spend")) == PARTS


async def test_a_stopping_gateway_sends_what_it_has(redis, redis_fails):
    redis_fails(3)
    for i in range(500):
        spend.charge(hash_key(f"sk-{i}"), Owner(f"user-{i}", ""), cost(1), AT + 7)
    await spend.close()
    assert len(await lists(redis)) == 500


async def test_a_stopping_gateway_does_not_wait_forever(redis, redis_fails, caplog):
    redis_fails(10**6)
    spend.charge(KEY, HONG, cost(1), AT + 7)
    began = time.perf_counter()
    await spend.close(0.1)
    assert time.perf_counter() - began < 1
    assert "lost" in caplog.text


# ─── Letting go of held money ─────────────────────────────────

ON_A, ON_ALL = "user:HONG:A", "user:HONG:*"
SLOT = AT // 600
HELD = name(part_of("HONG"), f"held:{SLOT}")
TODAY, YESTERDAY = (name(part_of("HONG"), key) for key in holds.usual_keys(time.time()))


def taught(paid=100, guessed=200, output=60, start=1000, whose="k:A"):
    return Lesson(whose, 0.8, paid, guessed, output, start)


async def test_the_cost_takes_the_place_of_what_was_held(redis):
    await redis.set(total(), 100)
    await redis.hset(HELD, mapping={ON_A: 30, ON_ALL: 50, "user:KIM:A": 7})
    await spend.charge(KEY, HONG, cost(5), AT + 7, Held(SLOT, {ON_A: 20, ON_ALL: 50}))
    assert await redis.get(total()) == "105"
    assert await redis.hgetall(HELD) == {ON_A: "10", "user:KIM:A": "7"}, "nothing stays behind of what is all let go"


async def test_a_call_without_a_cost_lets_go_too(redis):
    await redis.set(total(), 100)
    await redis.hset(HELD, ON_A, 20)
    await spend.charge(KEY, HONG, None, AT + 7, Held(SLOT, {ON_A: 20}))
    assert await redis.get(total()) == "100"
    assert await redis.keys("*}held:*") == await redis.keys("*}spend") == []


async def test_calls_that_end_together_let_go_together(redis):
    earlier = name(part_of("HONG"), f"held:{SLOT - 1}")
    await redis.hset(HELD, ON_A, 1000)
    await redis.hset(earlier, ON_A, 1000)
    ends = [
        spend.charge(KEY, HONG, cost(5) if i % 2 else None, AT + 7, Held(SLOT - i % 5 // 4, {ON_A: 3}))
        for i in range(100)
    ]
    await asyncio.gather(*ends)
    assert (await redis.hget(HELD, ON_A), await redis.hget(earlier, ON_A)) == (str(1000 - 240), str(1000 - 60))


async def test_an_answer_that_got_lost_does_not_let_go_twice(redis, redis_fails):
    await redis.hset(HELD, ON_A, 100)
    redis_fails(2, after=True)
    await spend.charge(KEY, HONG, cost(5), AT + 7, Held(SLOT, {ON_A: 20}), taught())
    await spend.close()
    assert await redis.hget(HELD, ON_A) == "80"
    assert await redis.hget(TODAY, "k:A") == "100 200 860"


async def test_what_nobody_holds_any_more_leaves_no_credit(redis):
    """Redis was emptied in between, or the money was let go because the call took so long."""
    await spend.charge(KEY, HONG, cost(5), AT + 7, Held(SLOT, {ON_A: 20}))
    assert await redis.keys("*}held:*") == []


async def test_answers_say_what_is_usual(redis):
    held = Held(SLOT, {ON_A: 1})
    await spend.charge(KEY, HONG, cost(5), AT + 7, held, taught())
    assert await redis.hgetall(TODAY) == {"k:A": "100 200 860"}
    await spend.charge(KEY, HONG, cost(5), AT + 7, held, taught(output=20, start=5))
    assert await redis.hgetall(TODAY) == {"k:A": "180 360 708"}
    assert 86400 < await redis.ttl(TODAY) <= 2 * 86400


async def test_what_was_usual_yesterday_goes_on(redis):
    await redis.hset(YESTERDAY, mapping={"k:A": "1000 2000 100", "k:B": "1 2 3"})
    await spend.charge(KEY, HONG, cost(5), AT + 7, Held(SLOT, {ON_A: 1}), taught(output=20))
    assert await redis.hgetall(TODAY) == {"k:A": "900 1800 100"}
    assert await redis.hgetall(YESTERDAY) == {"k:B": "1 2 3"}, "it is kept once"


async def test_what_was_learned_during_an_outage_adds_up_to_the_same(redis, redis_fails):
    await redis.hset(TODAY, "k:A", "1000 2000 100")
    await redis.hset(HELD, mapping={ON_A: 100, ON_ALL: 100})
    redis_fails(10**6)
    for i in range(1000):
        spend.charge(KEY, HONG, cost(1), AT + 7, Held(SLOT, {ON_A: 0, ON_ALL: 0}), taught(output=60 + i % 2))
    for _ in range(20):
        spend.charge(KEY, HONG, None, AT + 7, Held(SLOT, {ON_A: 1, ON_ALL: 2}))
    await asyncio.sleep(0.05)
    waiting = [unsent for box in spend._outboxes for unsent in box.unsent.values()]
    assert len(waiting) <= 3 and all(len(x.lessons) <= 1 and len(x.held) <= 2 for x in waiting)
    redis_fails(0)
    await spend.close()
    assert await redis.hget(TODAY, "k:A") == "500 1000 303"
    assert await redis.hgetall(HELD) == {ON_A: "80", ON_ALL: "60"}


async def test_a_stopping_gateway_waits_for_what_comes_while_it_sends(redis, redis_fails):
    of_kim = name(part_of("KIM"), f"held:{SLOT}")
    await redis.hset(of_kim, "user:KIM:A", 20)
    redis_fails(2)
    spend.charge(KEY, HONG, cost(5), AT + 7)
    closing = asyncio.create_task(spend.close())
    await asyncio.sleep(0.01)
    spend.charge(hash_key("sk-kim"), Owner("KIM", ""), None, AT + 7, Held(SLOT, {"user:KIM:A": 20}))
    await closing
    assert not await redis.exists(of_kim)


# ─── Loading totals ───────────────────────────────────────────


DECEMBER = Window(MONTH, 0, FOREVER, "2027-01-01")


def ending(seconds):
    return DECEMBER._replace(ends_at=time.time() + seconds)


def budget(user="HONG", model="A", window=DECEMBER):
    return Budget("user", user, model, 50, ("", user, ""), window, part_of(user))


@pytest.fixture
def asked(everybody_has_budgets, backend) -> PlayedBackend:
    return backend


async def test_totals_start_from_the_ledger(asked, redis):
    asked.totals = {("user", "", "HONG", "", "A"): 30, ("user", "", "HONG", "", "*"): 45}
    await spend.load([budget(window=ending(1000)), budget(model="*"), budget("KIM")])
    assert await redis.mget(total(), total(model="*"), total(subject="KIM")) == ["30", "45", "0"]
    assert 1500 < await redis.ttl(total()) <= 1600, "ten minutes longer than the period, because clocks differ"
    assert await redis.ttl(total(model="*")) > 10**8


async def test_totals_of_different_periods_are_loaded_at_once(asked, redis):
    today = Window("1d@2026-12-23T00", 0, FOREVER, "2026-12-24")
    one = ("user", "", "HONG", "", "A")
    asked.totals = {(MONTH, *one): 30, (today.id, *one): 4}
    await spend.load([budget(), budget(window=today)])
    assert await redis.mget(total(), total(window=today.id)) == ["30", "4"]
    assert asked.asked_windows == [{MONTH, today.id}]


async def test_the_first_total_loaded_stays(asked, redis):
    for nanos in (10, 12):
        asked.totals = {("user", "", "HONG", "", "A"): nanos}
        await spend.load([budget()])
    assert await redis.get(total()) == "10"


async def test_many_missing_totals_cost_a_handful_of_questions(asked, redis):
    await asyncio.gather(*(spend.load([budget(f"user-{i % 1500}")]) for i in range(3000)))
    assert len(await redis.keys("*}spent:*")) == 1500
    assert len(asked.asked_totals) <= 4 and max(map(len, asked.asked_totals)) <= 1000


async def test_a_period_that_has_just_begun_starts_at_nothing(asked, redis):
    """Everybody's starts at the same moment, and the ledger knows of nothing yet."""
    asked.totals = {("user", "", "HONG", "", "A"): 30, ("user", "", "HONG", "", "B"): 40}
    today = Window("1d@2026-12-23T00", time.time() - 5, time.time() + 1000, "")
    await spend.load([budget(window=today), budget(model="B")])
    assert await redis.mget(total(window=today.id), total(model="B")) == ["0", "40"]
    assert asked.asked_windows == [{MONTH}]
    assert 1500 < await redis.ttl(total(window=today.id)) <= 1600
    began = today._replace(id="1d@2026-12-22T00", starts_at=time.time() - 65)
    await spend.load([budget(window=began)])
    assert await redis.get(total(window=began.id)) == "30", "the ledger may know more after a minute"


async def test_a_new_period_starts_without_the_backend(asked, redis):
    asked.status = 500
    await spend.load([budget()])
    today = Window("1d@2026-12-23T00", time.time(), FOREVER, "")
    await spend.load([budget(), budget(window=today)])
    assert await redis.mget(total(), total(window=today.id)) == [None, "0"]


async def test_nothing_is_loaded_without_the_backend_or_redis(asked, redis, redis_fails):
    asked.status = 500
    await spend.load([budget()])
    assert await redis.keys("*}spent:*") == []
    asked.status = 200
    spend.forget()
    redis_fails(1)
    await spend.load([budget()])
    assert await redis.keys("*}spent:*") == []
    await spend.load([budget()])
    assert await redis.get(total()) == "0"


async def test_totals_of_other_shards_are_loaded_while_one_is_away(asked, redis, redis_fails):
    redis_fails(1, whose="HONG")
    await asyncio.gather(spend.load([budget()]), spend.load([budget("KIM")]))
    assert await redis.mget(total(), total(subject="KIM")) == [None, "0"]


async def test_nobody_waits_long_for_a_slow_backend(asked, redis, monkeypatch):
    monkeypatch.setattr(limit_rules, "PATIENCE", 0.05)
    asked.takes, asked.totals = 0.2, {("user", "", "HONG", "", "A"): 30}
    began = time.perf_counter()
    await spend.load([budget()])
    assert time.perf_counter() - began < 0.15
    assert await redis.get(total()) is None
    await asyncio.sleep(0.3)
    assert await redis.get(total()) == "30", "it arrives for the next calls"


async def test_the_total_of_a_team_is_asked_for_once(asked, redis):
    asked.takes = 0.05
    team = Budget("team", "team-x", "A", 50, ("team-x", "", ""), DECEMBER, part_of("team-x"))
    await asyncio.gather(*(spend.load([team, budget(f"user-{i}")]) for i in range(1500)))
    assert sum(t[0] == "team" for totals in asked.asked_totals for t in totals) == 1
    assert len(await redis.keys("*}spent:*")) == 1501


async def test_a_caller_that_leaves_does_not_disturb_who_waits_for_the_same_total(asked, redis):
    asked.takes = 0.05
    first, second = (asyncio.create_task(spend.load([budget()])) for _ in range(2))
    await asyncio.sleep(0.01)
    first.cancel()
    await second
    assert await redis.get(total()) == "0"


async def test_after_a_failure_nobody_waits_until_the_backend_answers(asked, redis):
    asked.failing = {"spend-totals"}
    await spend.load([budget()])
    asked.failing, asked.takes = set(), 0.1
    for seconds, questions in ((4, 0), (2, 1)):
        asked.now += seconds
        began = time.perf_counter()
        await spend.load([budget()])
        assert time.perf_counter() - began < 0.05
        await asyncio.sleep(0.2)
        assert len(asked.asked_totals) == questions
    async with asyncio.timeout(5):
        while await redis.get(total()) != "0":
            await asyncio.sleep(0.02)


# ─── Catching up with the ledger ──────────────────────────────


SHARDS = 3  # of the cluster these tests may run on


@pytest.fixture
def at_once(monkeypatch):
    """No pause between two looks at the totals, and one look is at every shard."""
    monkeypatch.setattr(spend, "_STEP", 0)
    monkeypatch.setattr(spend, "_ROUND", 0)
    look = spend.catch_up

    async def everywhere():
        await shards.run([])
        for _ in shards.layout():
            await look()

    monkeypatch.setattr(spend, "catch_up", everywhere)


async def test_what_the_ledger_learns_later_reaches_the_total(asked, redis, at_once):
    asked.totals = {("user", "", "HONG", "", "A"): 10}
    await spend.load([budget(window=ending(1000))])
    await redis.incrby(total(), 5)
    asked.totals = {("user", "", "HONG", "", "A"): 40}  # what was spent during an outage was still on its way
    await spend.catch_up()
    assert await redis.get(total()) == "40"
    assert 1500 < await redis.ttl(total()) <= 1600


async def test_a_total_that_knows_more_than_the_ledger_stays(asked, redis, at_once):
    asked.totals = {("user", "", "HONG", "", "A"): 10}
    await spend.load([budget()])
    await redis.incrby(total(), 5)
    await spend.catch_up()
    assert len(asked.asked_totals) == 2 and await redis.get(total()) == "15"


async def test_catching_up_starts_no_total(asked, redis, at_once):
    await spend.load([budget()])
    asked.takes = 0.05
    looking = asyncio.create_task(spend.catch_up())
    await asyncio.sleep(0.02)
    await redis.delete(total())
    asked.totals = {("user", "", "HONG", "", "A"): 40}
    await looking
    assert len(asked.asked_totals) == 2 and await redis.keys("*}spent:*") == []


async def test_every_kind_of_total_is_found_by_its_name(asked, redis, at_once):
    names = {
        total(): ("user", "", "HONG", "", "A"),
        total(model="*"): ("user", "", "HONG", "", "*"),
        total("team_user", "team-x:HONG", "org/{llama}:8b"): ("team_user", "team-x", "HONG", "", "org/{llama}:8b"),
        total("key", KEY, "llama:8b"): ("key", "", "", KEY, "llama:8b"),
        total("team", "team-x"): ("team", "team-x", "", "", "A"),
    }
    asked.totals = {name: i + 1 for i, name in enumerate(names.values())}
    await redis.mset(dict.fromkeys(names, 0))
    await spend.catch_up()
    assert await redis.mget(names) == ["1", "2", "3", "4", "5"]


async def test_different_periods_are_asked_for_at_once(asked, redis, at_once):
    today = "1d@2026-12-23T00"
    asked.totals = {(MONTH, "user", "", "HONG", "", "A"): 30, (today, "user", "", "HONG", "", "A"): 4}
    await redis.mset({total(): 0, total(window=today): 0})
    await spend.catch_up()
    assert asked.asked_windows == [{MONTH, today}]
    assert await redis.mget(total(), total(window=today)) == ["30", "4"]


async def test_many_totals_are_looked_at_bit_by_bit(asked, redis, at_once):
    await redis.mset({total("user", f"user-{i}"): 0 for i in range(5000)})
    await spend.catch_up()
    assert sum(map(len, asked.asked_totals)) < 5000, "not all at once"
    for _ in range(8):
        await spend.catch_up()
    assert len({t for totals in asked.asked_totals for t in totals}) == 5000
    assert max(map(len, asked.asked_totals)) <= 1000


async def test_the_gateways_take_turns(asked, redis, monkeypatch):
    await redis.set(total(), 0)
    await asyncio.gather(*(spend.catch_up() for _ in range(5 * SHARDS)))
    assert len(asked.asked_totals) == 1
    await asyncio.sleep(1.1)
    for _ in range(SHARDS):
        await spend.catch_up()
    assert len(asked.asked_totals) == 1, "all totals were looked at, so there is time until the next round"


async def test_more_shards_do_not_mean_more_work_for_the_portal(asked, cluster, monkeypatch):
    """All gateways together look at one shard a second, whichever it is."""
    monkeypatch.setattr(spend, "_STEP", 0.2)
    await cluster.mset({total("user", f"user-{i}"): 0 for i in range(9000)})
    await spend.catch_up()  # finds the shards
    asked.asked_totals.clear()
    began, looks = time.perf_counter(), 0
    while time.perf_counter() - began < 1.2:
        await asyncio.gather(*(spend.catch_up() for _ in range(4)))
        looks += 4
        await asyncio.sleep(0.01)
    assert looks > 60 and 4 <= len(asked.asked_totals) <= 9, "about one each 0.2 seconds"


async def test_the_next_round_makes_up_for_a_backend_that_failed(asked, redis, at_once):
    await redis.set(total(), 0)
    asked.failing = {"spend-totals"}
    await spend.catch_up()
    assert [limit.rpm for limit in await rules_for("sk-new", "A")] == [100], "the limits stay on"
    asked.failing, asked.totals = set(), {("user", "", "HONG", "", "A"): 40}
    await spend.catch_up()
    assert await redis.get(total()) == "40"


async def test_catching_up_goes_on_after_any_error(asked, redis, redis_fails, at_once, monkeypatch, caplog):
    monkeypatch.setattr(spend, "_STEP", 0.01)
    await redis.set(total(), 0)
    asked.totals = {("user", "", "HONG", "", "A"): 40}
    really, broken = spend.catch_up, [ValueError("unexpected")]

    async def once_broken():
        if broken:
            raise broken.pop()
        await really()

    monkeypatch.setattr(spend, "catch_up", once_broken)
    redis_fails(2)
    running = asyncio.create_task(spend.keep_up())
    for _ in range(100):
        if await redis.get(total()) == "40":
            break
        await asyncio.sleep(0.02)
    running.cancel()
    assert await redis.get(total()) == "40" and "unexpected" in caplog.text

"""Adding what answers cost to the totals in Redis, once, whatever happens on the way."""

import asyncio
import json
import time

import pytest
from limit_state import PlayedBackend
from redis.exceptions import TimeoutError as RedisTimeout

from app import rate_limit, spend
from app.cost import Cost, Tokens
from app.limit_rules import Budget, hash_key, rules_for

MONTH = "2026-12"
HONG = ("HONG", "")
KEY = hash_key("sk-hong")
PART = f"gwspend:{int(KEY[:4], 16) % 64}"
FIELD = json.dumps([MONTH, KEY, "HONG", "", "A", "a1"], separators=(",", ":"))


def cost(nanos=5, model="A", tokens=(10, 20, 30, 40)):
    return Cost(model, "a1", nanos, Tokens(*tokens))


def total(scope="user", subject="HONG", model="A"):
    return rate_limit.total_key(MONTH, scope, subject, model)


async def lists(redis):
    """All unwritten rows, by field."""
    found = {}
    for name in await redis.keys("gwspend:*"):
        found |= await redis.hgetall(name)
    return found


@pytest.fixture
def redis_fails(monkeypatch):
    """``fail(times, after=False)``: Redis does not answer, with ``after`` although it did what was asked."""
    really, left = rate_limit.run, {"times": 0, "after": False}

    async def run(calls):
        if left["times"] <= 0:
            return await really(calls)
        left["times"] -= 1
        if left["after"]:
            await really(calls)
        raise RedisTimeout("no answer")

    def fail(times, after=False):
        left.update(times=times, after=after)

    monkeypatch.setattr(rate_limit, "run", run)
    monkeypatch.setattr(spend, "_TRY_AGAIN", 0.02)
    fail.left = left
    return fail


async def test_a_cost_is_added_to_every_total_that_exists(redis):
    exists = [total(), total(model="*"), total("key", KEY)]
    for name in exists:
        await redis.set(name, 100)
    await spend.charge(KEY, HONG, cost(5), MONTH)
    await spend.charge(KEY, HONG, cost(7), MONTH)
    assert [await redis.get(name) for name in exists] == ["112"] * 3
    assert sorted(await redis.keys("gwspent:*")) == sorted(exists), "a missing total stays missing"


async def test_a_team_key_costs_its_team_and_not_the_personal_total(redis):
    team = [total("team_user", "team-x:HONG"), total("team", "team-x"), total("key", KEY)]
    for name in [total(), *team]:
        await redis.set(name, 0)
    await spend.charge(KEY, ("HONG", "team-x"), cost(5), MONTH)
    assert [await redis.get(name) for name in [total(), *team]] == ["0", "5", "5", "5"]


async def test_costs_gather_in_a_list_until_they_are_written(redis):
    await spend.charge(KEY, HONG, cost(5), MONTH)
    await spend.charge(KEY, HONG, cost(6, tokens=(1, 1, 1, 1)), MONTH)
    await spend.charge(KEY, None, cost(7), MONTH)
    unknown = json.dumps([MONTH, KEY, None, None, "A", "a1"], separators=(",", ":"))
    assert await redis.hgetall(PART) == {FIELD: "11 2 11 21 31 41", unknown: "7 1 10 20 30 40"}
    assert await redis.ttl(PART) == -1, "Redis may drop what has an expiry when memory runs out"


async def test_an_unknown_key_counts_for_itself(redis):
    await redis.set(total("key", KEY), 0)
    await spend.charge(KEY, None, cost(7), MONTH)
    assert await redis.get(total("key", KEY)) == "7"


async def test_large_sums_stay_exact(redis):
    await redis.set(total(), 9_000 * 10**9)
    for _ in range(3):
        await spend.charge(KEY, HONG, cost(3_000 * 10**9 + 1, tokens=(10**9, 0, 0, 0)), MONTH)
    assert await redis.get(total()) == str(18_000 * 10**9 + 3)
    assert await redis.hget(PART, FIELD) == f"{9_000 * 10**9 + 3} 3 {3 * 10**9} 0 0 0"


async def test_an_answer_that_got_lost_does_not_add_twice(redis, redis_fails):
    await redis.set(total(), 100)
    redis_fails(2, after=True)
    await spend.charge(KEY, HONG, cost(5), MONTH)
    await spend.close()
    assert await redis.get(total()) == "105"
    assert await redis.hget(PART, FIELD) == "5 1 10 20 30 40"


async def test_costs_wait_while_redis_is_away(redis, redis_fails):
    await redis.set(total(), 100)
    redis_fails(10**6)
    for _ in range(3):
        await asyncio.wait_for(spend.charge(KEY, HONG, cost(5), MONTH), timeout=0.5)
    await asyncio.wait_for(spend.charge(hash_key("sk-other"), ("KIM", ""), cost(1), MONTH), timeout=0.5)
    assert await redis.get(total()) == "100"
    redis_fails(0)
    await spend.close()
    assert await redis.get(total()) == "115"
    assert (await lists(redis))[FIELD] == "15 3 30 60 90 120" and len(await lists(redis)) == 2


async def test_an_outage_takes_memory_per_caller_and_not_per_call(redis, redis_fails):
    redis_fails(10**6)
    for _ in range(1000):
        spend.charge(KEY, HONG, cost(1), MONTH)
    await asyncio.sleep(0.05)
    assert len(spend._unsent) <= 2
    redis_fails(0)
    await spend.close()
    assert (await lists(redis))[FIELD].split()[:2] == ["1000", "1000"]


async def test_1000_costs_at_once_are_all_there(redis):
    keys = [hash_key(f"sk-{i}") for i in range(1000)]
    await redis.set(total("team", "team-x"), 0)
    await asyncio.gather(*(spend.charge(k, (f"user-{i}", "team-x"), cost(i), MONTH) for i, k in enumerate(keys)))
    assert await redis.get(total("team", "team-x")) == str(sum(range(1000)))
    assert len(await lists(redis)) == 1000
    assert len(await redis.keys("gwspend:*")) == 64


async def test_a_stopping_gateway_sends_what_it_has(redis, redis_fails):
    redis_fails(3)
    for i in range(500):
        spend.charge(hash_key(f"sk-{i}"), HONG, cost(1), MONTH)
    await spend.close()
    assert len(await lists(redis)) == 500


async def test_a_stopping_gateway_does_not_wait_forever(redis, redis_fails, caplog):
    redis_fails(10**6)
    spend.charge(KEY, HONG, cost(1), MONTH)
    began = time.perf_counter()
    await spend.close(0.1)
    assert time.perf_counter() - began < 1
    assert "lost" in caplog.text


# ─── Loading totals ───────────────────────────────────────────


def budget(user="HONG", model="A"):
    return Budget("user", user, model, 50, ("", user, ""))


@pytest.fixture
async def asked(backend, redis) -> PlayedBackend:
    """The backend, after the gateway has read what a month is."""
    backend.months = [[MONTH, time.time() + 1000]]
    await rules_for("sk-hong", "A")
    return backend


async def test_totals_start_from_the_ledger(asked, redis):
    asked.totals = {("user", "", "HONG", "", "A"): 30, ("user", "", "HONG", "", "*"): 45}
    await spend.load(MONTH, [budget(), budget(model="*"), budget("KIM")])
    assert [await redis.get(total(*s)) for s in (("user", "HONG"), ("user", "HONG", "*"), ("user", "KIM"))] == [
        "30",
        "45",
        "0",
    ]
    assert 86_400 < await redis.ttl(total()) <= 87_400, "a day longer than the month"


async def test_the_first_total_loaded_stays(asked, redis):
    for nanos in (10, 12):
        asked.totals = {("user", "", "HONG", "", "A"): nanos}
        await spend.load(MONTH, [budget()])
    assert await redis.get(total()) == "10"


async def test_many_missing_totals_cost_a_handful_of_questions(asked, redis):
    await asyncio.gather(*(spend.load(MONTH, [budget(f"user-{i % 1500}")]) for i in range(3000)))
    assert len(await redis.keys("gwspent:*")) == 1500
    assert len(asked.asked_totals) <= 4 and max(map(len, asked.asked_totals)) <= 1000


async def test_nothing_is_loaded_without_the_backend_or_redis(asked, redis, redis_fails):
    asked.status = 500
    await spend.load(MONTH, [budget()])
    asked.status = 200
    asked.now += 60
    redis_fails(1)
    await spend.load(MONTH, [budget()])
    assert await redis.keys("gwspent:*") == []
    await spend.load(MONTH, [budget()])
    assert await redis.get(total()) == "0"

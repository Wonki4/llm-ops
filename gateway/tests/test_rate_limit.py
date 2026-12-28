"""Counting requests and tokens per model against a real Redis."""

import asyncio
import time
from collections import Counter
from dataclasses import replace

import pytest
from limit_state import forget
from redis.asyncio import Redis
from redis.exceptions import TryAgainError

from app import holds, rate_limit, shards
from app.config import settings
from app.holds import Call
from app.limit_rules import Budget, Limit, Window
from app.rate_limit import InUse, Missing, Refusal, Reservation, Spent

PART = 7


def limit(scope, subject, rpm=None, tpm=None, model="A", part=PART):
    return Limit(scope=scope, subject=subject, model=model, rpm=rpm, tpm=tpm, part=part)


async def counted(redis) -> dict[str, dict[str, int]]:
    """Counters by scope and subject, whatever the minute."""
    found = {}
    for key in await redis.keys("*"):
        values = await redis.hgetall(key)
        found[key.split(":", 1)[1].rsplit(":", 1)[0]] = {k: int(v) for k, v in values.items()}
    return found


# ─── Requests per minute ──────────────────────────────────────


async def test_personal_team_member_and_key_limits_together(redis):
    """The example in the design: 100 for personal keys, 60 per team member, 30 per key."""

    def through(key, team):
        return [limit("key", key, 30), limit("team_user", f"{team}:HONG", 60) if team else limit("user", "HONG", 100)]

    async def send(key, team, n):
        results = [await rate_limit.acquire({x: (1, 0) for x in through(key, team)}) for _ in range(n)]
        refused = [r for r in results if isinstance(r, Refusal)]
        return n - len(refused), {r.limit.scope for r in refused}

    assert await send("k1", "X", 40) == (30, {"key"})
    assert await send("k2", "X", 40) == (30, {"key"})
    # Two keys used up the 60 of this person in team X, so a third key gets nothing there.
    assert await send("k3", "X", 5) == (0, {"team_user"})
    # Team Y counts on its own, and so do the personal keys: their 100 are all left.
    assert await send("k4", "Y", 40) == (30, {"key"})
    assert [await send(f"p{i}", None, 40) for i in range(3)] == [(30, {"key"})] * 3
    assert await send("p3", None, 40) == (10, {"user"})
    assert (await counted(redis))["user:HONG:A"] == {"r": 100}


async def test_a_refused_request_adds_to_no_counter(redis):
    tight, loose = limit("key", "k", 1), limit("user", "HONG", 100, 1000)
    await rate_limit.acquire({loose: (1, 10), tight: (1, 10)})
    before = await counted(redis)
    refusal = await rate_limit.acquire({loose: (1, 10), tight: (1, 10)})
    assert (refusal.limit, refusal.dimension) == (tight, "rpm")
    assert 1 <= refusal.retry_after <= 60
    assert await counted(redis) == before


async def test_concurrent_requests_pass_exactly_the_limit(redis):
    one = limit("user", "HONG", 50)
    results = await asyncio.gather(*(rate_limit.acquire({one: (1, 0)}) for _ in range(200)))
    assert sum(not isinstance(r, Refusal) for r in results) == 50


async def test_models_do_not_share_a_counter(redis):
    assert not isinstance(await rate_limit.acquire({limit("user", "HONG", 1, model="A"): (1, 0)}), Refusal)
    assert not isinstance(await rate_limit.acquire({limit("user", "HONG", 1, model="B"): (1, 0)}), Refusal)


async def test_one_request_may_call_a_model_twice(redis):
    assert isinstance(await rate_limit.acquire({limit("user", "HONG", 1): (2, 0)}), Refusal)


# ─── Tokens per minute ────────────────────────────────────────


async def test_tokens_are_reserved_and_then_corrected(redis):
    one = limit("user", "HONG", tpm=1000)
    first = await rate_limit.acquire({one: (1, 400)})
    assert (await counted(redis))["user:HONG:A"] == {"t": 400}
    refusal = await rate_limit.acquire({one: (1, 700)})
    assert refusal.dimension == "tpm"
    await rate_limit.settle(first, {one: 150})
    assert (await counted(redis))["user:HONG:A"] == {"t": 150}
    assert not isinstance(await rate_limit.acquire({one: (1, 700)}), Refusal)


async def test_a_request_larger_than_the_limit_passes_when_nothing_was_used(redis):
    one = limit("user", "HONG", tpm=100)
    big = await rate_limit.acquire({one: (1, 5000)})
    assert not isinstance(big, Refusal)
    assert isinstance(await rate_limit.acquire({one: (1, 1)}), Refusal)
    await rate_limit.settle(big, {one: 5000})
    assert (await counted(redis))["user:HONG:A"] == {"t": 5000}


async def test_a_response_that_ends_in_a_later_minute_counts_there(redis):
    one = limit("user", "HONG", tpm=1000)
    held = await rate_limit.acquire({one: (1, 400)})
    started_earlier = rate_limit.Reservation(minute=held.minute - 1, reserved=held.reserved)
    await redis.flushdb()
    await rate_limit.settle(started_earlier, {one: 250})
    assert (await counted(redis))["user:HONG:A"] == {"t": 250}


async def test_a_correction_never_leaves_a_credit(redis):
    one = limit("user", "HONG", tpm=1000)
    held = await rate_limit.acquire({one: (1, 400)})
    await redis.flushdb()  # Redis restarted in between
    await rate_limit.settle(held, {one: 100})
    assert (await counted(redis))["user:HONG:A"] == {"t": 0}


async def test_counters_go_away_soon_after_their_minute(redis):
    async def left():
        (key,) = await redis.keys("*")
        return await redis.ttl(key)

    one = limit("user", "HONG", 5, 1000)
    held = await rate_limit.acquire({one: (1, 400)})
    assert 0 < await left() <= 65
    await rate_limit.settle(held, {one: 100})
    assert 0 < await left() <= 65
    # The correction can be the first to write a counter: after a restart, or in a later minute.
    for minute, used in ((held.minute, 100), (held.minute, 900), (held.minute - 1, 250)):
        await redis.flushdb()
        await rate_limit.settle(rate_limit.Reservation(minute, held.reserved), {one: used})
        assert 0 < await left() <= 65


async def test_redis_that_lost_its_scripts_is_fine(redis):
    one = limit("user", "HONG", 5)
    await rate_limit.acquire({one: (1, 0)})
    await redis.script_flush()
    await rate_limit.acquire({one: (1, 0)})
    assert (await counted(redis))["user:HONG:A"] == {"r": 2}


async def test_nobody_goes_uncounted_when_many_call_at_once(redis):
    """Callers must not run out of connections, or wait in line for one until they give up."""
    one = limit("team", "X", 1_000_000)

    async def keep_calling():
        return [await rate_limit.acquire({one: (1, 0)}) for _ in range(40)]

    results = await asyncio.gather(*(keep_calling() for _ in range(1000)))
    assert sum(r is None for calls in results for r in calls) == 0
    assert (await counted(redis))["team:X:A"] == {"r": 40_000}


# ─── Trouble ──────────────────────────────────────────────────


async def test_a_connection_that_redis_closed_is_replaced(redis):
    one = limit("user", "HONG", 2)
    await rate_limit.acquire({one: (1, 0)})
    server = shards._home[PART].redis.connection_pool.connection_kwargs
    async with Redis(host=server["host"], port=server["port"]) as beside:
        await beside.client_kill_filter(skipme=True)
    assert isinstance(await rate_limit.acquire({one: (1, 0)}), Reservation)
    assert isinstance(await rate_limit.acquire({one: (1, 0)}), Refusal)


async def test_an_unreachable_redis_lets_requests_through(redis, monkeypatch, caplog):
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:1/0")
    forget()
    assert await rate_limit.acquire({limit("user", "HONG", 1): (1, 0)}) is None
    assert "ConnectionError: " in caplog.text and "127.0.0.1:1" in caplog.text, "what is wrong, and where"


async def test_a_part_that_cannot_be_counted_is_alone_with_that(redis, monkeypatch, caplog):
    """While its slot moves to another shard Redis refuses its scripts."""
    send = shards.send

    async def moving(calls):
        answers = await send(calls)
        return [TryAgainError("TRYAGAIN") if call.part == PART else x for call, x in zip(calls, answers, strict=True)]

    monkeypatch.setattr(shards, "send", moving)
    here, elsewhere = limit("user", "HONG", 1), limit("user", "KIM", 1, part=PART + 1)
    assert await asyncio.gather(*(rate_limit.acquire({here: (1, 0)}) for _ in range(50))) == [None] * 50
    assert len(caplog.records) == 1, "one line a second is enough"
    assert isinstance(await rate_limit.acquire({elsewhere: (1, 0)}), Reservation)
    assert isinstance(await rate_limit.acquire({elsewhere: (1, 0)}), Refusal)
    monkeypatch.setattr(shards, "send", send)
    assert await rate_limit.acquire({here: (1, 0)}), "counted again at once"


async def test_people_of_all_shards_are_counted_at_the_same_time(redis):
    everybody = [limit("user", f"user-{i}", 2, part=i % shards.PARTS) for i in range(500)]
    results = await asyncio.gather(*(rate_limit.acquire({one: (1, 0)}) for one in everybody for _ in range(3)))
    assert sum(isinstance(r, Reservation) for r in results) == 1000
    assert sum(isinstance(r, Refusal) for r in results) == 500


# ─── On or off ────────────────────────────────────────────────


@pytest.mark.parametrize("missing", ["redis_url", "backend_base_url", "backend_api_key"])
def test_the_feature_is_off_unless_everything_is_set(monkeypatch, missing):
    for name in ("redis_url", "backend_base_url", "backend_api_key"):
        monkeypatch.setattr(settings, name, "" if name == missing else "set")
    assert not rate_limit.is_enabled()


# ─── Budgets ──────────────────────────────────────────────────

DECEMBER = Window("1mo@2026-12-01T00", 0, 4e9, "2027-01-01")
TODAY = Window("1d@2026-12-23T00", 0, 4e9, "2026-12-24")


def budget(nanos, subject="HONG", model="A", window=DECEMBER):
    return Budget("user", subject, model, nanos, ("", subject, ""), window, PART)


async def spent(redis, amount, *budgets):
    for x in budgets:
        await redis.set(shards.name(PART, rate_limit.total_key(x.window.id, x.scope, x.subject, x.model)), amount)


@pytest.mark.parametrize(
    ("amount", "allowed", "passes"), [(49, 50, True), (50, 50, False), (51, 50, False), (0, 0, False)]
)
async def test_a_budget_blocks_when_it_is_reached(redis, amount, allowed, passes):
    held = budget(allowed)
    await spent(redis, amount, held)
    answer = await rate_limit.acquire({}, [held])
    assert isinstance(answer, Reservation) if passes else answer == Spent(held)


async def test_large_amounts_are_compared_exactly(redis):
    held = budget(1_000_000_000 * 10**9)
    await spent(redis, held.nanos - 1000, held)
    assert isinstance(await rate_limit.acquire({}, [held]), Reservation)
    await spent(redis, held.nanos, held)
    assert await rate_limit.acquire({}, [held]) == Spent(held)


async def test_the_budget_that_is_reached_is_named(redis):
    held = [budget(50), budget(80, model="*"), budget(90, subject="KIM")]
    await spent(redis, 80, *held)
    assert await rate_limit.acquire({}, held[1:]) == Spent(held[1])


async def test_a_refused_call_counts_for_no_limit(redis):
    held = budget(50)
    await spent(redis, 50, held)
    assert await rate_limit.acquire({limit("user", "HONG", 5, 100): (1, 10)}, [held]) == Spent(held)
    assert await redis.keys("*limit:*") == []


async def test_limits_count_as_before_beside_a_budget(redis):
    held, once = budget(50), limit("user", "HONG", rpm=1, tpm=100)
    await spent(redis, 0, held)
    answer = await rate_limit.acquire({once: (1, 30)}, [held])
    assert answer.reserved == {once: 30}
    refused = await rate_limit.acquire({once: (1, 30)}, [held])
    assert (refused.limit, refused.dimension) == (once, "rpm")


async def test_missing_totals_are_named_before_anything_is_counted(redis):
    held = [budget(50), budget(80, model="*"), budget(90, subject="KIM")]
    await spent(redis, 0, held[1])
    answer = await rate_limit.acquire({limit("user", "HONG", rpm=5): (1, 0)}, held)
    assert answer == Missing([held[0], held[2]])
    assert await redis.keys("*limit:*") == []


async def test_a_total_that_cannot_be_loaded_lets_the_call_through(redis):
    held = [budget(50), budget(80, model="*")]
    counted_too = limit("user", "HONG", rpm=5)
    answer = await rate_limit.acquire({counted_too: (1, 0)}, held, skip_missing=True)
    assert isinstance(answer, Reservation)
    assert await counted(redis) == {"user:HONG:A": {"r": 1}}
    await spent(redis, 80, held[1])
    assert await rate_limit.acquire({}, held, skip_missing=True) == Spent(held[1])


async def test_a_day_and_a_month_are_counted_apart(redis):
    day, month = budget(5, window=TODAY), budget(50, model="*")
    await spent(redis, 20, month)
    await spent(redis, 4, day)
    assert isinstance(await rate_limit.acquire({}, [day, month]), Reservation)
    await spent(redis, 5, day)
    assert await rate_limit.acquire({}, [day, month]) == Spent(day)


# ─── Money of calls in progress ───────────────────────────────


def calling(model="A", *, input=100, most=-1, times=1, is_called=True, price=(1e-9, 2e-9), share=1.0, start=100.0):
    """100 nano-dollars for the input and 200 for the output, unless told otherwise."""
    return Call((model,), f"k:{model}", "HONG", times, is_called, input, most, price, share, start)


async def held(redis, slot="*") -> dict[str, int]:
    """What is held, whenever that was, by whose it is."""
    found = Counter()
    for key in await redis.keys(f"*}}held:{slot}"):
        found.update({field: int(n) for field, n in (await redis.hgetall(key)).items()})
    return dict(found)


async def usual(redis, day, numbers, field="k:A"):
    """What the key had, ``day`` days ago."""
    await redis.hset(shards.name(PART, holds.usual_keys(time.time() - day * 86400)[0]), field, numbers)


async def test_calls_at_once_stop_when_what_they_may_cost_reaches_the_budget(redis):
    one = budget(1000)
    await spent(redis, 0, one)
    answers = await asyncio.gather(*(rate_limit.acquire({}, [one], [calling()]) for _ in range(20)))
    passed = [x for x in answers if isinstance(x, Reservation)]
    assert len(passed) == 4, "0, 300, 600 and 900 are below 1000"
    assert [x for x in answers if x != InUse(one)] == passed
    assert await held(redis) == {"user:HONG:A": 1200}
    assert all(x.held.amounts == {"user:HONG:A": 300} for x in passed)
    assert {str(x.held.slot) for x in passed} == {k.rsplit(":", 1)[1] for k in await redis.keys("*}held:*")}


async def test_what_was_spent_counts_too(redis):
    one = budget(1000)
    await spent(redis, 700, one)
    assert isinstance(await rate_limit.acquire({}, [one], [calling()]), Reservation)
    assert await rate_limit.acquire({}, [one], [calling()]) == InUse(one)


async def test_a_call_may_cost_more_than_what_is_left(redis):
    """Otherwise the last of the money could never be used, and large calls would not pass a small budget at all."""
    one = budget(1000)
    await spent(redis, 999, one)
    assert isinstance(await rate_limit.acquire({}, [one], [calling(input=10**6)]), Reservation)


async def test_a_refused_call_holds_nothing(redis):
    one, other, once = budget(1000), budget(100, model="*"), limit("user", "HONG", rpm=1)
    await spent(redis, 0, one, other)
    assert isinstance(await rate_limit.acquire({once: (1, 0)}, [one], [calling()]), Reservation)
    before = await held(redis)
    assert isinstance(await rate_limit.acquire({once: (1, 0)}, [one], [calling()]), Refusal)
    await spent(redis, 100, other)
    assert await rate_limit.acquire({}, [one, other], [calling()]) == Spent(other)
    assert await rate_limit.acquire({}, [one, budget(50, subject="KIM")], [calling()]) == Missing(
        [budget(50, subject="KIM")]
    )
    assert await held(redis) == before


async def test_a_budget_that_is_used_up_is_named_before_one_in_use(redis):
    busy, over = budget(100), budget(500, model="*")
    await spent(redis, 0, busy, over)
    await rate_limit.acquire({}, [busy], [calling()])
    await spent(redis, 500, over)
    assert await rate_limit.acquire({}, [busy, over], [calling()]) == Spent(over)


async def test_a_call_refused_for_a_moment_uses_no_rpm(redis):
    one, once = budget(100), limit("user", "HONG", rpm=5)
    await spent(redis, 0, one)
    for _ in range(3):
        await rate_limit.acquire({once: (1, 0)}, [one], [calling()])
    assert (await redis.hgetall((await redis.keys("*}limit:*"))[0])) == {"r": "1"}


@pytest.mark.parametrize(
    ("days_ago", "numbers", "more", "amount"),
    [
        (0, "9000 9000 150", {}, 100 + 300),
        # (paid + 1000 x share to start with) / (guessed + 1000) of the input
        (0, "800 9000 150", {}, 18 + 300),
        (1, "800 9000 150", {}, 18 + 300),
        (2, "800 9000 150", {}, 300),
        (0, "800 9000 150", {"share": 3.0}, 38 + 300),
        (0, "999999 0 150", {}, 1000 + 300),  # never more than ten times the guess
        # Short answers do not make the next one short: what others have on the model is held all the same.
        (0, "9000 9000 20", {}, 100 + 200),
        (0, "0 0 0", {}, 100 + 200),
        (0, "9000 9000 20", {"most": 60}, 100 + 120),
        (0, "9000 9000 5000", {"most": 60}, 100 + 120),
        (0, "9000 9000 20", {"most": 0}, 100),
        (0, "9000 9000 150", {"times": 3}, 3 * 400),
    ],
)
async def test_what_is_usual_for_the_key_says_how_much_is_held(redis, days_ago, numbers, more, amount):
    one = budget(10**6)
    await spent(redis, 0, one)
    await usual(redis, days_ago, numbers)
    await rate_limit.acquire({}, [one], [calling(**more)])
    assert await held(redis) == {"user:HONG:A": amount}


async def test_todays_numbers_come_before_yesterdays(redis):
    one = budget(10**6)
    await spent(redis, 0, one)
    await usual(redis, 1, "9000 9000 5000")
    await usual(redis, 0, "9000 9000 150")
    await rate_limit.acquire({}, [one], [calling()])
    assert await held(redis) == {"user:HONG:A": 400}


async def test_every_budget_holds_what_can_be_spent_of_it(redis):
    """A and B are called, and C or D only if they fail. Each call then costs what the dearest it may end at does."""
    budgets = [budget(10**6, model=m) for m in ("A", "B", "C", "D", "*")]
    await spent(redis, 0, *budgets)
    instead = [calling(m, input=n, is_called=False, times=3) for m, n in (("C", 600), ("D", 10))]
    calls = [calling("A", times=2), calling("B", input=1000), *instead]
    answer = await rate_limit.acquire({}, budgets, calls)
    amounts = {"user:HONG:A": 600, "user:HONG:B": 1200, "user:HONG:C": 2400, "user:HONG:D": 630}
    amounts["user:HONG:*"] = 2 * 800 + 1200
    assert await held(redis) == amounts == answer.held.amounts


async def test_a_free_call_may_end_at_a_model_that_is_not(redis):
    budgets = [budget(10**6, model=m) for m in ("A", "B", "*")]
    await spent(redis, 0, *budgets)
    calls = [calling(price=(0.0, 0.0), times=2), calling("B", is_called=False, times=2)]
    await rate_limit.acquire({}, budgets, calls)
    assert await held(redis) == {"user:HONG:B": 600, "user:HONG:*": 600}


async def test_a_name_for_two_models_is_held_for_both(redis):
    budgets = [budget(10**6, model=m) for m in ("A", "B", "*")]
    await spent(redis, 0, *budgets)
    await rate_limit.acquire({}, budgets, [calling()._replace(models=("A", "B"))])
    assert await held(redis) == {"user:HONG:A": 300, "user:HONG:B": 300, "user:HONG:*": 300}


async def test_a_free_model_holds_nothing_and_a_dear_one_beside_it_does(redis):
    budgets = [budget(10**6, model=m) for m in ("A", "B", "*")]
    await spent(redis, 0, *budgets)
    free = calling(price=(0.0, 0.0))
    answer = await rate_limit.acquire({}, budgets, [free])
    assert isinstance(answer, Reservation) and answer.held is None and await held(redis) == {}
    await rate_limit.acquire({}, budgets, [free, calling("B")])
    assert await held(redis) == {"user:HONG:B": 300, "user:HONG:*": 300}


async def test_a_call_that_passes_without_a_total_is_held_all_the_same(redis):
    one = budget(500)
    assert isinstance(await rate_limit.acquire({}, [one], [calling()], skip_missing=True), Reservation)
    assert isinstance(await rate_limit.acquire({}, [one], [calling()], skip_missing=True), Reservation)
    await spent(redis, 0, one)
    assert await rate_limit.acquire({}, [one], [calling()]) == InUse(one)


async def test_held_money_is_let_go_after_ten_to_twenty_minutes(redis):
    one = budget(1000)
    await spent(redis, 0, one)
    slot = (await redis.time())[0] // 600
    for ago, passes in ((2, True), (1, False)):
        await redis.hset(shards.name(PART, f"held:{slot - ago}"), "user:HONG:A", 1000)
        assert isinstance(await rate_limit.acquire({}, [one], [calling()]), Reservation) == passes
    assert 2 * 86400 < await redis.ttl(shards.name(PART, f"held:{slot}")) <= 3 * 86400


async def test_a_call_that_began_before_midnight_is_held_against_the_new_day(redis):
    yesterday = budget(1000, window=TODAY._replace(id="1d@2026-12-22T00"))
    today = budget(1000, window=TODAY)
    await spent(redis, 0, yesterday, today)
    for _ in range(4):
        await rate_limit.acquire({}, [yesterday], [calling()])
    assert await rate_limit.acquire({}, [today], [calling()]) == InUse(today)


async def test_absurd_prices_do_not_break_the_count(redis):
    """A script that fails lets its call through, and nothing is counted."""
    budgets = [budget(10**18), budget(10**18, model="*")]
    await spent(redis, 0, *budgets)
    for dollars in (1e-300, 1e6, 1e300):
        call = calling(price=(dollars, dollars), input=10**9, times=100_000)
        answer = await rate_limit.acquire({}, budgets, [call, call._replace(is_called=False)])
        assert isinstance(answer, Reservation), dollars


async def test_without_a_budget_nothing_is_held(redis):
    await rate_limit.acquire({limit("user", "HONG", 5): (1, 0)}, [], [calling()])
    assert len(await redis.keys("*")) == 1


async def test_everybody_holds_their_own_at_the_same_time(redis):
    everybody = [replace(budget(1000, subject=f"user-{i}"), part=i % shards.PARTS) for i in range(200)]
    for one in everybody:
        await redis.set(shards.name(one.part, rate_limit.total_of(one)), 0)
    answers = await asyncio.gather(*(rate_limit.acquire({}, [x], [calling()]) for x in everybody for _ in range(10)))
    assert sum(isinstance(x, Reservation) for x in answers) == 800
    assert sum(isinstance(x, InUse) for x in answers) == 1200

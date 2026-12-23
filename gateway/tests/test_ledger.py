"""Writing what was spent to the portal: once a minute, once per cost, whoever stops in between."""

import asyncio
import json

import httpx
import pytest

from app import ledger, limit_rules, rate_limit, spend
from app.cost import Cost, Tokens
from app.limit_rules import Owner, hash_key, rules_for
from app.main import app
from app.shards import PARTS, name, part_of

AT = 1_798_000_200  # a quarter of an hour starts
KEY = hash_key("sk-hong")
PART = part_of("HONG")
ROW = [AT, KEY, "HONG", "", "A", "a1", 5, 1, 10, 20, 30, 40]


async def use(key_hash=KEY, nanos=5, user="HONG"):
    await spend.charge(key_hash, Owner(user, ""), Cost("A", "a1", nanos, Tokens(10, 20, 30, 40)), AT + 7)


async def left(redis):
    return sorted([*await redis.keys("*}spend"), *await redis.keys("*}claimed*")])


async def older(redis, seconds):
    for claimed in await redis.keys("*}claimed"):
        for number in await redis.zrange(claimed, 0, -1):
            await redis.zincrby(claimed, -seconds, number)


async def test_a_list_is_written_and_goes_away(backend, redis):
    await use()
    await ledger.hand_over((PART + 1) % PARTS)
    assert backend.written == {}
    await ledger.hand_over(PART)
    [(number, rows)] = backend.written.items()
    assert rows == [ROW] and len(number) <= 64
    assert await left(redis) == []


async def test_an_empty_list_costs_no_question(backend, redis):
    await ledger.hand_over(PART)
    assert backend.written == {}


async def test_two_gateways_write_a_list_once(backend, redis):
    await use()
    await asyncio.gather(*(ledger.hand_over(PART) for _ in range(5)))
    assert list(backend.written.values()) == [[ROW]]


async def test_a_list_has_its_turn_once_a_minute(backend, redis):
    await use()
    await ledger.hand_over(PART)
    await use(nanos=7)
    await ledger.hand_over(PART)
    assert len(backend.written) == 1
    assert 45 < await redis.ttl(name(PART, "turn")) <= 50


async def test_a_lost_answer_repeats_the_same_number(backend, redis):
    await use()
    backend.hangs = True  # writes it down, and does not say so
    await ledger.hand_over(PART)
    assert len(backend.written) == 1
    backend.hangs = False
    await older(redis, 31)
    await ledger.hand_over(PART)
    assert list(backend.written.values()) == [[ROW]]
    assert backend.asked_to_write == 2
    assert await left(redis) == []


async def test_a_gateway_that_died_is_taken_over_after_30_seconds(backend, redis):
    await use()
    backend.failing = {"spend"}
    await ledger.hand_over(PART)
    backend.failing = set()
    await older(redis, 28)
    await ledger.hand_over(PART)
    assert backend.written == {}
    await older(redis, 3)
    await ledger.hand_over(PART)
    assert list(backend.written.values()) == [[ROW]]


async def test_costs_that_arrive_meanwhile_are_kept(backend, redis, monkeypatch):
    await use()
    answer = backend.answer

    def more_is_spent(request):
        if request.url.path.endswith("/spend"):
            asyncio.get_running_loop().create_task(use(nanos=7))
        return answer(request)

    monkeypatch.setattr(backend, "answer", more_is_spent)
    await ledger.hand_over(PART)
    await spend.close()
    assert list(backend.written.values()) == [[ROW]]
    [open_list] = await left(redis)
    assert [v.split()[0] for v in (await redis.hgetall(open_list)).values()] == ["7"]


async def test_only_one_list_of_a_part_waits(backend, redis):
    """While the portal is away an open list only adds up, but every claimed one would stay."""
    backend.failing = {"spend"}
    for _ in range(3):
        await use()
        await redis.delete(name(PART, "turn"))
        await ledger.hand_over(PART)
    assert await redis.zcard(name(PART, "claimed")) == 1
    assert len(await left(redis)) == 3, "the open list, the claimed one, and the list of claimed ones"
    backend.failing = set()
    await older(redis, 60)
    await ledger.hand_over(PART)
    assert [[row[6] for row in rows] for rows in backend.written.values()] == [[5], [10]]
    assert await left(redis) == []


async def test_a_long_list_goes_in_pieces(backend, redis, monkeypatch):
    """All members of a team are in one list, and a team can be the whole company."""
    monkeypatch.setattr(ledger, "_ROWS_AT_ONCE", 500)
    fields = {json.dumps([AT, hash_key(f"sk-{i}"), f"user-{i}", "", "A", "a1"]): f"{i} 1 0 0 0 0" for i in range(2300)}
    await redis.hset(name(PART, "spend"), mapping=fields)
    answer, asked = backend.answer, []

    def fails_once(request):
        if request.url.path.endswith("/spend"):
            asked.append(json.loads(request.content)["id"])
            if len(asked) == 3:
                return httpx.Response(500)
        return answer(request)

    monkeypatch.setattr(backend, "answer", fails_once)
    await ledger.hand_over(PART)
    assert len(backend.written) == 2
    await older(redis, 31)
    await ledger.hand_over(PART)
    assert asked[3:] == [*asked[:3], *asked[-2:]], "the same numbers again, and the rest"
    assert [len(rows) for rows in backend.written.values()] == [500, 500, 500, 500, 300]
    assert sorted(row[6] for rows in backend.written.values() for row in rows) == list(range(2300))
    assert await left(redis) == []


async def test_a_replica_that_takes_over_while_a_list_is_read_loses_nothing(backend, redis, monkeypatch):
    """Every server goes through a list in an order of its own, so what the last one said does not lead on."""
    fields = {json.dumps([AT, hash_key(f"sk-{i}"), f"user-{i}", "", "A", "a1"]): f"{i} 1 0 0 0 0" for i in range(5000)}
    await redis.hset(name(PART, "spend"), mapping=fields)
    run_one, asked = ledger.run_one, []

    async def with_a_change(script):
        if script.lua == ledger._READ:
            asked.append(script)
            if len(asked) == 2:  # the page it should have been is not seen
                script = script._replace(args=(await run_one(script))[1][:1])
        return await run_one(script)

    monkeypatch.setattr(ledger, "run_one", with_a_change)
    await ledger.hand_over(PART)
    [rows] = backend.written.values()
    assert sorted(row[6] for row in rows) == list(range(5000))


async def test_a_portal_that_was_away_gets_the_lists_of_all_parts(backend, redis):
    backend.failing = {"spend"}
    for i in range(200):
        await use(hash_key(f"sk-{i}"), user=f"user-{i}")
    for part in range(PARTS):
        await ledger.hand_over(part)
    backend.failing = set()
    await older(redis, 60)
    for part in range(PARTS):
        await ledger.hand_over(part)
    assert sum(len(rows) for rows in backend.written.values()) == 200
    assert await left(redis) == []


async def test_a_failing_ledger_leaves_the_limits_on(backend, redis):
    await use()
    backend.failing = {"spend"}
    await ledger.hand_over(PART)
    assert [limit.rpm for limit in await rules_for("sk-new", "A")] == [100]
    # The other way around, too: what is spent is written although other questions fail.
    backend.failing = {"key-owners"}
    assert await rules_for("sk-newer", "A") == []
    await older(redis, 31)
    await ledger.hand_over(PART)
    assert len(backend.written) == 1


async def test_a_big_list_has_time_to_be_written(backend, redis, monkeypatch):
    seen = []
    client = limit_rules.httpx.AsyncClient
    monkeypatch.setattr(limit_rules.httpx, "AsyncClient", lambda **kw: seen.append(kw["timeout"]) or client(**kw))
    await use()
    await ledger.hand_over(PART)
    assert seen == [httpx.Timeout(30.0, connect=1.0)]


async def test_the_loop_goes_on_after_any_error(backend, redis, monkeypatch, caplog):
    tried = []

    async def hand_over(part):
        tried.append(part)
        if len(tried) < 4:
            raise [RuntimeError("odd"), OSError("no network"), KeyError("odd")][len(tried) - 1]

    monkeypatch.setattr(ledger, "hand_over", hand_over)
    monkeypatch.setattr(ledger, "_TURN", 0.01)
    running = asyncio.create_task(ledger.run())
    await asyncio.sleep(0.1)
    running.cancel()
    assert len(tried) >= 5
    assert [(b - a) % PARTS for a, b in zip(tried, tried[1:], strict=False)] == [1] * (len(tried) - 1)


async def test_a_slow_gateway_leaves_no_list_out(backend, redis, monkeypatch):
    tried = []

    async def hand_over(part):
        tried.append(part)
        await asyncio.sleep(0.03)  # three turns

    monkeypatch.setattr(ledger, "hand_over", hand_over)
    monkeypatch.setattr(ledger, "_TURN", 0.01)
    running = asyncio.create_task(ledger.run())
    await asyncio.sleep(0.25)
    running.cancel()
    assert [(b - a) % PARTS for a, b in zip(tried, tried[1:], strict=False)] == [1] * (len(tried) - 1)


async def test_the_application_writes_while_it_runs_and_sends_the_rest_when_it_stops(backend, redis, monkeypatch):
    monkeypatch.setattr(ledger, "_TURN", 0.001)
    async with app.router.lifespan_context(app):
        await use()
        for _ in range(200):
            if backend.written:
                break
            await asyncio.sleep(0.01)
        assert list(backend.written.values()) == [[ROW]]
        spend.charge(hash_key("sk-last"), None, Cost("A", "", 1, Tokens(1, 0, 0, 0)), AT)
    found = [*await left(redis), *(r for rows in list(backend.written.values())[1:] for r in rows)]
    assert found, "it is in Redis, or already with the portal"


async def test_without_redis_nothing_runs(monkeypatch):
    monkeypatch.setattr(rate_limit, "is_enabled", lambda: False)
    monkeypatch.setattr(ledger, "run", lambda: pytest.fail("it must not start"))
    async with app.router.lifespan_context(app):
        pass

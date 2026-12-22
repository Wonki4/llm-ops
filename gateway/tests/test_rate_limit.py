"""Counting requests and tokens per model against a real Redis."""

import asyncio
import os

import pytest
from limit_state import forget
from redis.asyncio import Redis

from app import rate_limit
from app.config import settings
from app.limit_rules import Limit
from app.rate_limit import Refusal


def limit(scope, subject, rpm=None, tpm=None, model="A"):
    return Limit(scope=scope, subject=subject, model=model, rpm=rpm, tpm=tpm)


@pytest.fixture
async def redis(monkeypatch):
    url = os.environ.get("RATE_LIMIT_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set RATE_LIMIT_TEST_REDIS_URL to a throwaway Redis to exercise counting")
    monkeypatch.setattr(settings, "redis_url", url)
    monkeypatch.setattr(settings, "backend_base_url", "http://backend:8000")
    monkeypatch.setattr(settings, "backend_api_key", "shared")
    forget()
    client = Redis.from_url(url, decode_responses=True)
    await client.flushdb()
    # A test must not straddle two minutes.
    seconds, _ = await client.time()
    if seconds % 60 > 55:
        await asyncio.sleep(60 - seconds % 60)
    yield client
    await client.aclose()
    forget()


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
    one = limit("user", "HONG", 5)
    await rate_limit.acquire({one: (1, 0)})
    await redis.client_kill_filter(skipme=True)
    await rate_limit.acquire({one: (1, 0)})
    assert (await counted(redis))["user:HONG:A"] == {"r": 2}


async def test_an_unreachable_redis_lets_requests_through(redis, monkeypatch, caplog):
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:1/0")
    forget()
    assert await rate_limit.acquire({limit("user", "HONG", 1): (1, 0)}) is None
    assert "Redis" in caplog.text


# ─── On or off ────────────────────────────────────────────────


@pytest.mark.parametrize("missing", ["redis_url", "backend_base_url", "backend_api_key"])
def test_the_feature_is_off_unless_everything_is_set(monkeypatch, missing):
    for name in ("redis_url", "backend_base_url", "backend_api_key"):
        monkeypatch.setattr(settings, name, "" if name == missing else "set")
    assert not rate_limit.is_enabled()

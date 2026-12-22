"""Counting requests and tokens per model against a real Redis."""

import asyncio
import json
import os

import httpx
import pytest
from limit_state import forget
from redis.asyncio import Redis

from app import rate_limit
from app.config import settings
from app.rate_limit import Limit, Refusal

_RealAsyncClient = httpx.AsyncClient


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


async def test_counters_go_away_by_themselves(redis):
    await rate_limit.acquire({limit("user", "HONG", 5): (1, 0)})
    (key,) = await redis.keys("*")
    assert 60 <= await redis.ttl(key) <= 120


async def test_redis_that_lost_its_scripts_is_fine(redis):
    one = limit("user", "HONG", 5)
    await rate_limit.acquire({one: (1, 0)})
    await redis.script_flush()
    await rate_limit.acquire({one: (1, 0)})
    assert (await counted(redis))["user:HONG:A"] == {"r": 2}


# ─── Trouble ──────────────────────────────────────────────────


async def test_an_unreachable_redis_lets_requests_through(redis, monkeypatch, caplog):
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:1/0")
    forget()
    assert await rate_limit.acquire({limit("user", "HONG", 1): (1, 0)}) is None
    assert "Redis" in caplog.text


# ─── Rules from the backend ───────────────────────────────────


class Backend:
    def __init__(self):
        self.asked = []
        self.status = 200
        self.hangs = False
        self.limits = [{"scope": "user", "subject": "HONG", "rpm": 100, "tpm": None}]

    async def handler(self, request):
        body = json.loads(request.content)
        self.asked.append((request.url.path, request.headers["x-api-key"], body))
        await asyncio.sleep(0)
        if self.hangs:
            raise httpx.ReadTimeout("no answer")
        model = "A" if body["model"] == "id-of-a" else body["model"]
        return httpx.Response(self.status, json={"limits": [{"model": model} | x for x in self.limits]})


@pytest.fixture
def backend(monkeypatch):
    played = Backend()
    monkeypatch.setattr(settings, "backend_base_url", "http://backend:8000")
    monkeypatch.setattr(settings, "backend_api_key", "shared")
    monkeypatch.setattr(
        rate_limit.httpx,
        "AsyncClient",
        lambda **kw: _RealAsyncClient(transport=httpx.MockTransport(played.handler), **kw),
    )
    played.now = 1000.0
    monkeypatch.setattr(rate_limit, "monotonic", lambda: played.now)
    forget()
    yield played
    forget()


async def test_rules_are_asked_by_key_hash_and_kept_for_30_seconds(backend):
    first = await rate_limit.rules_for("sk-secret", "A")
    assert first == [limit("user", "HONG", 100)]
    path, api_key, body = backend.asked[0]
    assert (path, api_key) == ("/api/external/rate-limits", "shared")
    assert body == {"key_hash": rate_limit.hash_key("sk-secret"), "model": "A"}
    assert "sk-secret" not in json.dumps(body)
    backend.now += 29
    await rate_limit.rules_for("sk-secret", "A")
    assert len(backend.asked) == 1
    backend.now += 2
    await rate_limit.rules_for("sk-secret", "A")
    assert len(backend.asked) == 2


async def test_concurrent_calls_ask_once(backend):
    await asyncio.gather(*(rate_limit.rules_for("sk-secret", "A") for _ in range(20)))
    assert len(backend.asked) == 1


async def test_a_deployment_id_is_counted_as_its_model(backend):
    assert await rate_limit.rules_for("sk-secret", "id-of-a") == [limit("user", "HONG", 100, model="A")]


async def test_old_rules_hold_for_ten_minutes_when_the_backend_is_down(backend, caplog):
    await rate_limit.rules_for("sk-secret", "A")
    backend.status = 503
    backend.now += 590
    assert await rate_limit.rules_for("sk-secret", "A") == [limit("user", "HONG", 100)]
    asked = len(backend.asked)
    await rate_limit.rules_for("sk-secret", "A")
    assert len(backend.asked) == asked, "a failing backend is not asked again for every request"
    backend.now += 30
    assert await rate_limit.rules_for("sk-secret", "A") == []
    assert "rate limits" in caplog.text.lower()
    backend.status = 200
    backend.now += 10
    assert await rate_limit.rules_for("sk-secret", "A") == [limit("user", "HONG", 100)]


async def test_only_the_first_request_waits_for_a_backend_that_hangs(backend):
    await rate_limit.rules_for("sk-secret", "A")
    backend.hangs = True
    backend.now += 31
    assert await rate_limit.rules_for("sk-secret", "A") == [limit("user", "HONG", 100)]
    assert len(backend.asked) == 2
    # No other request asks for a while, whatever its key and model.
    assert await rate_limit.rules_for("sk-secret", "A") == [limit("user", "HONG", 100)]
    assert await rate_limit.rules_for("sk-other", "B") == []
    assert len(backend.asked) == 2
    # Later one asks again, and gets its answer without waiting for the backend's.
    backend.now += 6
    asking = asyncio.create_task(rate_limit.rules_for("sk-other", "B"))
    await asyncio.sleep(0)
    assert asking.done() and asking.result() == []
    await asyncio.sleep(0.05)
    assert len(backend.asked) == 3
    # The first answer ends it.
    backend.hangs = False
    backend.now += 6
    assert await rate_limit.rules_for("sk-other", "B") == []
    await asyncio.sleep(0.05)
    assert await rate_limit.rules_for("sk-other", "B") == [limit("user", "HONG", 100, model="B")]
    assert await rate_limit.rules_for("sk-third", "C") == [limit("user", "HONG", 100, model="C")]


async def test_an_error_about_one_request_says_nothing_about_the_others(backend):
    """Nobody may switch the limits off for everyone with a request the backend cannot answer."""
    backend.status = 500
    assert await rate_limit.rules_for("sk-secret", "odd") == []
    backend.status = 200
    assert await rate_limit.rules_for("sk-other", "A") == [limit("user", "HONG", 100)]


async def test_the_rule_cache_does_not_grow_without_end(backend, monkeypatch):
    monkeypatch.setattr(rate_limit, "_MAX_CACHED", 10)
    for i in range(50):
        await rate_limit.rules_for("sk-secret", f"model-{i}")
    assert len(rate_limit._rules) <= 10


async def test_an_absurdly_long_model_name_is_not_looked_up(backend):
    assert await rate_limit.rules_for("sk-secret", "x" * 5000) == []
    assert backend.asked == []


@pytest.mark.parametrize("missing", ["redis_url", "backend_base_url", "backend_api_key"])
def test_the_feature_is_off_unless_everything_is_set(monkeypatch, missing):
    for name in ("redis_url", "backend_base_url", "backend_api_key"):
        monkeypatch.setattr(settings, name, "" if name == missing else "set")
    assert not rate_limit.is_enabled()

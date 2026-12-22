"""Fixtures of the tests of the limits and budgets."""

import asyncio
import os

import httpx
import pytest
from limit_state import PlayedBackend, RealAsyncClient, Upstreams, forget, rule
from redis.asyncio import Redis

import app.proxy as proxy
from app import limit_rules, spend
from app.config import settings


@pytest.fixture
def backend(monkeypatch):
    """The portal backend as the gateway sees it. ``backend.now`` is the clock of what the gateway remembers."""
    played = PlayedBackend(rule("user", 100))
    played.now = 1000.0
    monkeypatch.setattr(settings, "backend_base_url", "http://backend:8000")
    monkeypatch.setattr(settings, "backend_api_key", "shared")

    async def handler(request):
        await asyncio.sleep(played.takes)
        return played.answer(request)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        limit_rules.httpx, "AsyncClient", lambda **kw: RealAsyncClient(**kw | {"transport": transport})
    )
    monkeypatch.setattr(limit_rules, "monotonic", lambda: played.now)
    monkeypatch.setattr(spend, "monotonic", lambda: played.now)
    monkeypatch.setattr(limit_rules, "_GATHER_AGING", 0)
    forget()
    yield played
    forget()


@pytest.fixture
def upstreams(monkeypatch):
    """What stands behind the gateway: the backend and LiteLLM."""
    up = Upstreams()

    def factory(*args, **kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(up.handler))
        return RealAsyncClient(*args, **kwargs)

    monkeypatch.setattr(proxy.httpx, "AsyncClient", factory)
    monkeypatch.setattr(proxy, "_LITELLM_BASE", "http://litellm:4000")
    monkeypatch.setattr(settings, "backend_base_url", "http://backend:8000")
    monkeypatch.setattr(settings, "backend_api_key", "shared")
    monkeypatch.setattr(settings, "redis_url", "")
    forget()
    yield up
    forget()


@pytest.fixture
async def redis(monkeypatch):
    """An empty Redis with the limits switched on. Name it after ``upstreams`` or ``backend``."""
    url = os.environ.get("RATE_LIMIT_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set RATE_LIMIT_TEST_REDIS_URL to a throwaway Redis to exercise the limits")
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

"""The table behind stored model metadata results, on a real PostgreSQL database."""

import os
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.services import kv_metadata_store as store

QWEN = {"config": {"model_type": "qwen2", "num_hidden_layers": 64}, "source": "mount"}


async def test_a_session_outside_the_portal_database_reports_the_store_unavailable():
    session = SimpleNamespace(bind=None)
    assert await store.load(session, "key") is store.UNAVAILABLE
    assert await store.save(session, "key", "/models/qwen", QWEN) is False
    await store.forget(session, "key")


@pytest.fixture
async def portals():
    """Two sessions on separate connections: the API and the worker."""
    url = os.environ.get("CLUSTER_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Use the migrated, isolated cluster test database")
    assert make_url(url).database.endswith("_test")
    engine = create_async_engine(url, pool_size=4, max_overflow=0)
    sessions = async_sessionmaker(engine)
    try:
        async with sessions() as api, sessions() as worker:
            yield api, worker
    finally:
        await engine.dispose()


@pytest.fixture
def key():
    return uuid.uuid4().hex + uuid.uuid4().hex


async def _age(session, key, interval):
    await session.execute(
        text("UPDATE custom_model_metadata SET fetched_at = now() - CAST(:interval AS interval) WHERE key = :key"),
        {"interval": interval, "key": key},
    )
    await session.commit()


async def test_what_one_process_stores_the_other_reads_without_waiting_for_a_commit(portals, key):
    api, worker = portals
    assert await store.load(worker, key) is None

    assert await store.save(api, key, "/models/qwen", QWEN) is True
    payload, age = await store.load(worker, key)
    assert payload == QWEN and 0 <= age < 5


async def test_a_new_result_replaces_the_old_one_and_restarts_its_age(portals, key):
    api, worker = portals
    await store.save(api, key, "/models/qwen", {"error": "config_missing"})
    await _age(api, key, timedelta(hours=2))
    assert (await store.load(worker, key))[1] > 7000

    await store.save(worker, key, "/models/qwen", QWEN)
    payload, age = await store.load(api, key)
    assert payload == QWEN and age < 5


async def test_a_forgotten_result_is_gone_for_every_process(portals, key):
    api, worker = portals
    await store.save(api, key, "/models/qwen", QWEN)
    await store.forget(worker, key)
    assert await store.load(api, key) is None


async def test_results_nobody_renewed_for_half_a_year_are_removed_when_another_is_stored(portals, key):
    api, worker = portals
    stale, recent = key, key[::-1]
    await store.save(api, stale, "/models/retired", QWEN)
    await store.save(api, recent, "/models/qwen", QWEN)
    await _age(api, stale, timedelta(days=181))
    await _age(api, recent, timedelta(days=179))

    await store.save(worker, uuid.uuid4().hex + uuid.uuid4().hex, "/models/other", QWEN)
    assert await store.load(api, stale) is None
    assert (await store.load(api, recent))[0] == QWEN


async def test_a_database_without_the_table_reports_the_store_unavailable(portals, key):
    api, _ = portals
    await api.execute(text("ALTER TABLE custom_model_metadata RENAME TO custom_model_metadata_absent"))
    await api.commit()
    try:
        assert await store.load(api, key) is store.UNAVAILABLE
        assert await store.save(api, key, "/models/qwen", QWEN) is False
        await store.forget(api, key)
    finally:
        await api.execute(text("ALTER TABLE custom_model_metadata_absent RENAME TO custom_model_metadata"))
        await api.commit()

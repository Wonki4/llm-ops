"""What LiteLLM's database says about one entry, and what ending a model does with it."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text

from app.db.models.custom_model_catalog import CustomModelCatalog, ModelStatus
from app.db.models.custom_model_deployment import CustomModelDeployment
from app.jobs import auto_deprecate
from app.services import litellm_entries

READ_ENTRY = litellm_entries.stored_entry  # before conftest puts its own in the place


@pytest.fixture
def in_db(db, monkeypatch):
    @asynccontextmanager
    async def session():
        yield db

    monkeypatch.setattr(litellm_entries, "litellm_session_factory", session)
    monkeypatch.setattr(auto_deprecate, "async_session_factory", session)
    return db


async def test_an_entry_is_read_from_the_database(in_db):
    await in_db.execute(
        text(
            'CREATE TEMP TABLE "LiteLLM_ProxyModelTable"'
            "(model_id text PRIMARY KEY, model_name text, litellm_params jsonb, model_info jsonb)"
        )
    )
    await in_db.execute(
        text(
            """INSERT INTO "LiteLLM_ProxyModelTable" VALUES
               ('a', 'glm', '{"model": "encrypted", "input_cost_per_token": 0.0000004}',
                '{"id": "a", "access_groups": ["vip"]}'),
               ('b', 'glm', '{}', '{"id": "b"}')"""
        )
    )
    assert await READ_ENTRY("a") == {
        "litellm_params": {"model": "encrypted", "input_cost_per_token": 4e-7},
        "model_info": {"id": "a", "access_groups": ["vip"]},
    }
    assert await READ_ENTRY("c") is None


async def test_a_model_that_ends_keeps_its_prices_and_groups_for_a_later_registration(
    in_db, servings, monkeypatch, stored_entry
):
    """Its deployment is out of LiteLLM after that, and the worker does not register it again."""
    connection = await in_db.connection()
    await connection.run_sync(CustomModelCatalog.__table__.create, checkfirst=True)
    ended = CustomModelCatalog(
        model_name="glm", display_name="GLM", status=ModelStatus.LTS, status_schedule={"deprecated": "2026-01-01"}
    )
    fields = {"namespace": "prod", "image": "i", "model_path": "/m", "ingress_host": "h"}
    ours = CustomModelDeployment(
        model_name="glm-a", litellm_model_name="glm", litellm_model_id="ours", litellm_wanted=True, **fields
    )
    other = CustomModelDeployment(model_name="qwen", litellm_model_id="other", litellm_wanted=True, **fields)
    in_db.add_all([ended, ours, other])
    await in_db.commit()
    stored_entry.return_value = {
        "litellm_params": {"input_cost_per_token": 4e-7}, "model_info": {"id": "ours", "access_groups": ["vip"]}
    }  # fmt: skip
    litellm = AsyncMock()
    litellm.get_model_info.return_value = [
        {"model_name": "glm", "model_info": {"id": "ours"}},
        {"model_name": "glm", "model_info": {"id": "typed-in"}},  # no deployment of the portal has it
        {"model_name": "qwen", "model_info": {"id": "other"}},
    ]
    monkeypatch.setattr(auto_deprecate, "LiteLLMClient", lambda: litellm)

    assert await auto_deprecate.run_auto_deprecation() == 1

    assert [call.args[0] for call in litellm.delete_model.await_args_list] == ["ours", "typed-in"]
    assert (ours.litellm_prices, ours.litellm_access_groups) == ({"input_cost_per_token": 4e-7}, ["vip"])
    assert (ours.litellm_model_id, ours.litellm_wanted) == (None, False)
    assert (other.litellm_model_id, other.litellm_wanted) == ("other", True)
    assert ended.status == ModelStatus.DEPRECATED

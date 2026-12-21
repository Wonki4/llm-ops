"""Saving a recipe reads its model metadata, so that it is stored before anyone opens the recipe."""

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import create_async_engine

from app.api import serving_recipes
from app.services.recipe_target import DefaultTarget
from tests.test_serving_recipes import _BODY, _recipe, _result

READING = {"pools": [{"role": "aggregated", "pending": True}]}
STORED = {"pools": [{"role": "aggregated", "pending": False}]}
RECIPES = "/api/admin/serving-recipes"


@pytest.fixture(autouse=True)
def _default_release(default_release_v11):
    """Saving a recipe reads the default llm-d release."""


@pytest.fixture
def portal(monkeypatch, mock_db):
    """A request on the portal database. The cluster side answers what the test tells it to."""
    engine = create_async_engine("postgresql+asyncpg://portal@db.invalid/portal")  # never connected
    mock_db.bind = engine
    rendered = AsyncMock(return_value=(SimpleNamespace(), None, [], []))
    estimate = AsyncMock(return_value=STORED)
    target = AsyncMock(return_value=DefaultTarget(None, None))
    monkeypatch.setattr(serving_recipes, "_render_recipe_target", rendered)
    monkeypatch.setattr(serving_recipes, "deployment_estimate", estimate)
    monkeypatch.setattr(serving_recipes, "default_target", target)
    monkeypatch.setattr(serving_recipes, "validation_marks", AsyncMock(return_value={}))  # its queries are not scripted
    monkeypatch.setattr(serving_recipes, "METADATA_POLL_SECONDS", 0, raising=False)
    yield SimpleNamespace(db=mock_db, rendered=rendered, estimate=estimate, target=target)
    engine.sync_engine.dispose()


async def settled():
    """Let the reads that saving started run to their end."""
    await asyncio.gather(*list(serving_recipes._METADATA_READS.values()))


async def test_saving_starts_the_read_on_the_default_target_and_follows_it_until_it_is_stored(portal):
    portal.estimate.side_effect = [READING, READING, STORED]

    await serving_recipes.read_metadata_after_save(portal.db, _recipe(model_path="/models/qwen"))

    target = portal.rendered.await_args.args[1]
    assert (target.model_path, target.cluster_id, target.namespace) == ("/models/qwen", None, None)
    assert portal.estimate.await_count == 3
    assert all(call.kwargs["start_metadata"] for call in portal.estimate.await_args_list)


async def test_saving_reads_the_metadata_on_the_target_the_recipe_screen_opens_with(portal):
    cluster_id = uuid.uuid4()
    portal.target.return_value = DefaultTarget(cluster_id, "research")
    portal.estimate.side_effect = [READING, STORED]

    await serving_recipes.read_metadata_after_save(portal.db, _recipe(gpu_type="A100"))

    assert portal.target.await_args.args[1].gpu_type == "A100"
    assert [(call.args[1].cluster_id, call.args[1].namespace) for call in portal.rendered.await_args_list] == [
        (cluster_id, "research"), (cluster_id, "research"),
    ]
    portal.target.assert_awaited_once()


async def test_a_read_that_does_not_finish_in_time_is_given_up(portal, monkeypatch):
    monkeypatch.setattr(serving_recipes, "METADATA_READ_SECONDS", 0, raising=False)
    portal.estimate.return_value = READING

    await serving_recipes.read_metadata_after_save(portal.db, _recipe())

    assert portal.estimate.await_count == 1


@pytest.mark.parametrize("failure", [HTTPException(400, "Unknown GPU type"), RuntimeError("cluster unreachable")])
async def test_a_recipe_that_cannot_be_sized_on_the_default_target_is_saved_all_the_same(portal, failure):
    portal.rendered.side_effect = failure

    await serving_recipes.read_metadata_after_save(portal.db, _recipe())

    portal.estimate.assert_not_awaited()


async def test_saving_again_replaces_the_read_of_the_earlier_version(portal):
    never = asyncio.Event()

    async def stuck(*args, **kwargs):
        await never.wait()

    recipe = _recipe()
    portal.estimate.side_effect = stuck
    earlier = serving_recipes.read_metadata_after_save(portal.db, recipe)
    await asyncio.sleep(0)

    portal.estimate.side_effect = None
    await serving_recipes.read_metadata_after_save(portal.db, recipe)

    await asyncio.gather(earlier, return_exceptions=True)
    assert earlier.cancelled()


async def test_a_session_that_is_not_the_portal_database_starts_no_read(mock_db):
    # The sessions unit tests pass in: saving a recipe there reaches no cluster.
    assert serving_recipes.read_metadata_after_save(mock_db, _recipe()) is None


async def test_creating_a_recipe_reads_its_model_metadata(portal, client_for_user, super_user):
    portal.db.execute = AsyncMock(return_value=_result(scalar=None))

    async with client_for_user(super_user) as client:
        response = await client.post(RECIPES, json=_BODY)
    await settled()

    assert response.status_code == 201
    assert portal.rendered.await_args.args[1].model_path == _BODY["model_path"]
    portal.estimate.assert_awaited_once()


async def test_editing_a_recipe_reads_the_metadata_of_what_was_saved(portal, client_for_user, super_user):
    recipe = _recipe(name="r1", model_path="/w/earlier")
    portal.db.execute = AsyncMock(side_effect=[_result(scalar=recipe), _result(scalar=recipe)])

    async with client_for_user(super_user) as client:
        response = await client.put(f"{RECIPES}/{recipe.id}", json={**_BODY, "model_path": "/w/edited"})
    await settled()

    assert response.status_code == 200
    assert portal.rendered.await_args.args[1].model_path == "/w/edited"
    portal.estimate.assert_awaited_once()

"""A recipe stores its llm-d router as a features dict: defaults, forced P/D, serving requirements."""

import types
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services import recipe_reapply

RECIPE = {"name": "r1", "model_path": "/w/llama", "image": "vllm:latest"}
PD_RECIPE = {
    **RECIPE, "serving_mode": "pd", "gpu_count": 8,
    "pd_config": {"prefill": {"replicas": 1}, "decode": {"replicas": 2}},
    "runtime": {"shm_size_gi": 16, "host_ipc": True},
}
URL = "/api/admin/serving-recipes"


@pytest.fixture(autouse=True)
def _free_name(mock_db):
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    mock_db.execute = AsyncMock(return_value=result)


async def test_saving_recipe_without_router_stores_mode_default(admin_client, default_release_v11):
    r = await admin_client.post(URL, json={**RECIPE, "serving_mode": "aggregated"})
    assert r.status_code == 201, r.text
    assert r.json()["router"]["features"].keys() == {"load_balance", "prefix_cache"}
    assert "aggregated_router" not in r.json()


async def test_pd_recipe_without_router_stores_pd_default(admin_client, default_release_v11):
    r = await admin_client.post(URL, json=PD_RECIPE)
    assert r.status_code == 201, r.text
    assert "pd_disagg" in r.json()["router"]["features"]


async def test_pd_recipe_forces_pd_disagg(admin_client, default_release_v11):
    body = {**PD_RECIPE, "router": {"features": {"prefix_affinity": {"peak_prefill_throughput": 1}}}}
    assert (await admin_client.post(URL, json=body)).status_code == 400


async def test_precise_recipe_gets_kv_events(admin_client, default_release_v11):
    body = {**RECIPE, "router": {"features": {"load_balance": {}, "prefix_cache": {}, "precise_prefix_cache": {}}}}
    r = await admin_client.post(URL, json=body)
    assert r.status_code == 201, r.text
    assert r.json()["runtime"]["kv_events"]["endpoint"] == "tcp://*:5556"
    assert r.json()["engine_args"]["block-size"] == 64


async def test_precise_recipe_on_other_engine_is_400(admin_client, default_release_v11):
    body = {**RECIPE, "engine": "sglang",
            "router": {"features": {"load_balance": {}, "prefix_cache": {}, "precise_prefix_cache": {}}}}
    assert (await admin_client.post(URL, json=body)).status_code == 400


async def test_old_router_keys_are_rejected(admin_client, default_release_v11):
    body = {**PD_RECIPE, "pd_config": {**PD_RECIPE["pd_config"], "router": {"values_yaml": "router: {}"}}}
    resp = await admin_client.post(URL, json=body)
    assert resp.status_code == 422 and "values_yaml" in resp.text and "extra" in resp.text.lower(), resp.text
    assert (await admin_client.post(URL, json={**RECIPE, "aggregated_router": {}})).status_code == 422
    assert (await admin_client.post(URL, json={**RECIPE, "aggregated_router": None})).status_code == 422


async def test_advanced_keeps_feature_rules(admin_client, default_release_v11):
    router = {"features": {"load_balance": {}, "prefix_affinity": {"peak_prefill_throughput": 1}},
              "epp": {"replicas": 2},
              "advanced": {"feature_set": "router-v1", "epp_config": "kind: EndpointPickerConfig"}}
    assert (await admin_client.post(URL, json={**RECIPE, "router": router})).status_code == 400


async def test_update_normalizes_router_too(admin_client, mock_db, default_release_v11):
    recipe = types.SimpleNamespace(id=uuid.uuid4(), name="r1", hf_repo_id=None, updated_by=None)
    result = MagicMock()
    result.scalar_one_or_none.return_value = recipe
    mock_db.execute = AsyncMock(return_value=result)
    bad = await admin_client.put(f"{URL}/{recipe.id}", json={**RECIPE, "router": {"features": {"nope": {}}}})
    assert bad.status_code == 400 and "nope" in bad.text


def test_reapply_copies_router():
    assert "router" in recipe_reapply.RECIPE_FIELDS
    assert "aggregated_router" not in recipe_reapply.RECIPE_FIELDS


def test_pd_router_keeps_only_ingress_class():
    from app.services.pd_serving import validate_pd_config

    out = validate_pd_config({"router": {"ingress_class": "internal"}}, engine="vllm", base_extra_args=None)
    assert out["router"] == {"ingress_class": "internal"}
    with pytest.raises(ValueError):
        validate_pd_config({"router": {"epp_tag": "v1"}}, engine="vllm", base_extra_args=None)
    assert "sidecar_image" not in validate_pd_config({"sidecar_image": "x"}, engine="vllm", base_extra_args=None)


async def test_save_update_with_fields_persists_router_requirements(mock_db, default_release_v11):
    from app.api.serving_recipes import RecipeBody, save_recipe_update

    precise = {"features": {"load_balance": {}, "prefix_cache": {}, "precise_prefix_cache": {}}}
    old = {"features": {"load_balance": {}}}

    from tests.test_serving_recipes import _recipe

    def recipe():
        return _recipe(hf_repo_id=None, router=old, runtime=None, engine_args=None, pd_config=None)

    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    mock_db.execute = AsyncMock(return_value=result)
    mock_db.refresh = AsyncMock()
    user = types.SimpleNamespace(user_id="u")
    body = RecipeBody(**RECIPE, router=precise)
    r = recipe()
    await save_recipe_update(r, body, user, mock_db, fields={"router"})
    assert "precise_prefix_cache" in r.router["features"]
    assert r.runtime["kv_events"]["endpoint"] == "tcp://*:5556" and r.engine_args["block-size"] == 64

    r = recipe()
    await save_recipe_update(r, RecipeBody(**RECIPE, serving_mode="aggregated"), user, mock_db, fields={"serving_mode"})
    assert r.router["features"].keys() == {"load_balance", "prefix_cache"}

    r = recipe()
    await save_recipe_update(r, RecipeBody(**RECIPE, description="d"), user, mock_db, fields={"description"})
    assert r.router is old and r.runtime is None and r.description == "d"

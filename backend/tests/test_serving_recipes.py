"""Serving recipe CRUD API — mock_db pattern (mirrors test_llmd.py)."""

import types
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api.serving_recipes import _serialize


@pytest.fixture(autouse=True)
def _default_release(default_release_v11):
    """Saving or previewing a router reads the default llm-d release."""


@pytest.fixture(autouse=True)
def without_validation_marks(monkeypatch):
    """These tests script every query of a request. The validation mark has tests of its own."""
    monkeypatch.setattr("app.api.serving_recipes.validation_marks", AsyncMock(return_value={}))


def _result(scalar=None, all_rows=None):
    r = MagicMock()
    r.scalar_one_or_none.return_value = scalar
    r.scalars.return_value.all.return_value = all_rows or []
    return r


def _recipe(**kw):
    base = dict(
        id=uuid.uuid4(), name="r1", description=None, model_path="/w/llama", image="vllm:latest",
        gpu_count=1, gpu_resource_key="nvidia.com/gpu", cpu_request=None, cpu_limit=None,
        memory_request=None, memory_limit=None, node_selector=None, tolerations=None,
        storages=[], vllm_extra_args=["--tensor-parallel-size", "2"],
        env=None, engine="vllm", engine_args=None,
        created_by=None, updated_by=None, created_at=None, updated_at=None,
    )
    base.update(kw)
    return types.SimpleNamespace(**base)


_BODY = {"name": "r1", "model_path": "/w/llama", "image": "vllm:latest",
         "vllm_extra_args": ["--tensor-parallel-size", "2"]}


@pytest.mark.parametrize(("path", "model_id", "expected"), [
    ("Qwen/Qwen3.5-32B", None, "Qwen/Qwen3.5-32B"),
    ("/weights/quantized", "Qwen/Qwen3.5-32B", "Qwen/Qwen3.5-32B"),
    ("/weights/Qwen/Qwen3.5-32B", None, None),
])
async def test_model_identity_is_independent_of_runtime_path(admin_client, mock_db, path, model_id, expected):
    mock_db.execute.return_value = _result()
    result = await admin_client.post("/api/admin/serving-recipes", json={
        **_BODY, "model_path": path, "hf_repo_id": model_id,
    })
    assert result.status_code == 201
    assert result.json()["hf_repo_id"] == expected and result.json()["model_path"] == path


async def test_older_recipe_client_preserves_assigned_model(admin_client, mock_db):
    recipe = _recipe(hf_repo_id="Qwen/Qwen3.5-32B")
    mock_db.execute.side_effect = [_result(scalar=recipe), _result(scalar=recipe)]
    result = await admin_client.put(f"/api/admin/serving-recipes/{recipe.id}", json=_BODY)
    assert result.status_code == 200 and result.json()["hf_repo_id"] == recipe.hf_repo_id == "Qwen/Qwen3.5-32B"


async def test_local_path_is_rejected_as_explicit_model_id(admin_client):
    result = await admin_client.post("/api/admin/serving-recipes", json={**_BODY, "hf_repo_id": "/weights/llama"})
    assert result.status_code == 422


def test_serialize_round_trips_fields():
    out = _serialize(_recipe(name="x", gpu_count=4))
    assert out["name"] == "x" and out["gpu_count"] == 4
    assert out["vllm_extra_args"] == ["--tensor-parallel-size", "2"]


async def test_create_recipe_201(client_for_user, super_user, mock_db):
    mock_db.execute = AsyncMock(return_value=_result(scalar=None))  # name is free
    async with client_for_user(super_user) as client:
        resp = await client.post("/api/admin/serving-recipes", json=_BODY)
    assert resp.status_code == 201
    body = resp.json()
    assert body["name"] == "r1" and body["model_path"] == "/w/llama"
    mock_db.add.assert_called_once()


async def test_create_duplicate_name_409(client_for_user, super_user, mock_db):
    mock_db.execute = AsyncMock(return_value=_result(scalar=_recipe()))  # name taken
    async with client_for_user(super_user) as client:
        resp = await client.post("/api/admin/serving-recipes", json=_BODY)
    assert resp.status_code == 409


async def test_create_missing_required_422(client_for_user, super_user, mock_db):
    async with client_for_user(super_user) as client:
        resp = await client.post("/api/admin/serving-recipes", json={"name": "r1"})  # no model_path/image
    assert resp.status_code == 422


async def test_create_bad_env_type_422(client_for_user, super_user, mock_db):
    async with client_for_user(super_user) as client:
        resp = await client.post(
            "/api/admin/serving-recipes",
            json={**_BODY, "env": ["not", "a", "dict"]},
        )
    assert resp.status_code == 422


async def test_list_recipes(client_for_user, super_user, mock_db):
    mock_db.execute = AsyncMock(return_value=_result(all_rows=[_recipe(name="a"), _recipe(name="b")]))
    async with client_for_user(super_user) as client:
        resp = await client.get("/api/admin/serving-recipes")
    assert resp.status_code == 200
    assert [r["name"] for r in resp.json()["recipes"]] == ["a", "b"]


async def test_get_missing_404(client_for_user, super_user, mock_db):
    mock_db.execute = AsyncMock(return_value=_result(scalar=None))
    async with client_for_user(super_user) as client:
        resp = await client.get(f"/api/admin/serving-recipes/{uuid.uuid4()}")
    assert resp.status_code == 404


async def test_delete_recipe(client_for_user, super_user, mock_db):
    mock_db.execute = AsyncMock(return_value=_result(scalar=_recipe()))
    mock_db.delete = AsyncMock()
    async with client_for_user(super_user) as client:
        resp = await client.delete(f"/api/admin/serving-recipes/{uuid.uuid4()}")
    assert resp.status_code == 200
    mock_db.delete.assert_awaited_once()


async def test_update_keep_same_name_ok(client_for_user, super_user, mock_db):
    rid = uuid.uuid4()
    recipe = _recipe(id=rid, name="r1")
    # _by_id -> recipe, then _by_name("r1") -> the SAME row (same id) => no 409.
    mock_db.execute = AsyncMock(side_effect=[_result(scalar=recipe), _result(scalar=recipe)])
    async with client_for_user(super_user) as client:
        resp = await client.put(f"/api/admin/serving-recipes/{rid}", json=_BODY)
    assert resp.status_code == 200
    assert resp.json()["name"] == "r1"


async def test_update_name_taken_by_other_409(client_for_user, super_user, mock_db):
    recipe = _recipe(id=uuid.uuid4(), name="r1")
    other = _recipe(id=uuid.uuid4(), name="r2")
    # _by_id -> recipe, then _by_name("r2") -> a DIFFERENT row => 409.
    mock_db.execute = AsyncMock(side_effect=[_result(scalar=recipe), _result(scalar=other)])
    async with client_for_user(super_user) as client:
        resp = await client.put(
            f"/api/admin/serving-recipes/{recipe.id}", json={**_BODY, "name": "r2"}
        )
    assert resp.status_code == 409


def test_serialize_includes_engine_fields():
    out = _serialize(_recipe(engine="sglang", engine_args={"tp-size": 2}))
    assert out["engine"] == "sglang"
    assert out["engine_args"] == {"tp-size": 2}
    assert _serialize(_recipe())["engine"] == "vllm"


async def test_create_sglang_recipe_round_trips_engine_args(client_for_user, super_user, mock_db):
    mock_db.execute = AsyncMock(return_value=_result(scalar=None))
    body = {**_BODY, "engine": "sglang", "engine_args": {"tp-size": 2, "trust-remote-code": True, "mem-fraction-static": 0.85}}
    async with client_for_user(super_user) as client:
        resp = await client.post("/api/admin/serving-recipes", json=body)
    assert resp.status_code == 201
    out = resp.json()
    assert out["engine"] == "sglang"
    assert out["engine_args"] == {"tp-size": 2, "trust-remote-code": True, "mem-fraction-static": 0.85}


async def test_create_defaults_engine_to_vllm(client_for_user, super_user, mock_db):
    mock_db.execute = AsyncMock(return_value=_result(scalar=None))
    async with client_for_user(super_user) as client:
        resp = await client.post("/api/admin/serving-recipes", json=_BODY)
    assert resp.status_code == 201
    assert resp.json()["engine"] == "vllm"
    assert resp.json()["engine_args"] is None


async def test_create_invalid_engine_422(client_for_user, super_user, mock_db):
    async with client_for_user(super_user) as client:
        resp = await client.post("/api/admin/serving-recipes", json={**_BODY, "engine": "tgi"})
    assert resp.status_code == 422


async def test_create_bad_engine_args_key_422(client_for_user, super_user, mock_db):
    async with client_for_user(super_user) as client:
        resp = await client.post("/api/admin/serving-recipes", json={**_BODY, "engine_args": {"--tp-size": 2}})
    assert resp.status_code == 422
    assert "--tp-size" in resp.text


# ─── Capture from a deployment: source_deployment_id back-link ────────────────


def _deployment(recipe_id=None):
    return types.SimpleNamespace(id=uuid.uuid4(), recipe_id=recipe_id)


async def test_create_from_deployment_links_unlinked_deployment(client_for_user, super_user, mock_db):
    dep = _deployment()
    # 1st execute: name lookup (free); 2nd: source deployment lookup.
    mock_db.execute = AsyncMock(side_effect=[_result(scalar=None), _result(scalar=dep)])
    async with client_for_user(super_user) as client:
        resp = await client.post(
            "/api/admin/serving-recipes", json={**_BODY, "source_deployment_id": str(dep.id)}
        )
    assert resp.status_code == 201
    body = resp.json()
    assert body["linked_deployment"] is True
    assert "source_deployment_id" not in body
    assert str(dep.recipe_id) == body["id"]


async def test_create_from_deployment_keeps_existing_recipe_link(client_for_user, super_user, mock_db):
    original = uuid.uuid4()
    dep = _deployment(recipe_id=original)
    mock_db.execute = AsyncMock(side_effect=[_result(scalar=None), _result(scalar=dep)])
    async with client_for_user(super_user) as client:
        resp = await client.post(
            "/api/admin/serving-recipes", json={**_BODY, "source_deployment_id": str(dep.id)}
        )
    assert resp.status_code == 201
    assert resp.json()["linked_deployment"] is False
    assert dep.recipe_id == original


async def test_create_from_missing_deployment_still_creates_recipe(client_for_user, super_user, mock_db):
    mock_db.execute = AsyncMock(side_effect=[_result(scalar=None), _result(scalar=None)])
    async with client_for_user(super_user) as client:
        resp = await client.post(
            "/api/admin/serving-recipes", json={**_BODY, "source_deployment_id": str(uuid.uuid4())}
        )
    assert resp.status_code == 201 and resp.json()["linked_deployment"] is False

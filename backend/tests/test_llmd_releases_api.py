"""llm-d release service, admin API and feature-set API."""

import types
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.db.models.custom_llmd_release import CustomLlmdRelease
from app.services import llmd_releases

BODY = {
    "name": "v1-test",
    "chart_repo": "ghcr.io/llm-d/charts",
    "chart_name": "llm-d-router",
    "chart_version": "v1.1.0",
    "feature_set": "router-v1",
    "epp_registry": "ghcr.io",
    "epp_repository": "llm-d/llm-d-router",
    "epp_tag": "v1.1.0",
    "envoy_repository": "docker.io/envoyproxy/envoy",
    "envoy_tag": "distroless-v1.40.2",
    "sidecar_repository": "ghcr.io/llm-d/llm-d-routing-sidecar",
    "sidecar_tag": "v1.1.0",
    "sidecar_args": ["--port=8000"],
    "description": None,
}


def _release(**kw) -> CustomLlmdRelease:
    data = {
        **BODY,
        "id": uuid.uuid4(),
        "is_default": False,
        "archived": False,
        "created_by": None,
        "updated_by": None,
        "created_at": None,
        "updated_at": None,
    }
    data.update(kw)
    return CustomLlmdRelease(**data)


def _as_body(rel: CustomLlmdRelease) -> dict:
    return {k: getattr(rel, k) for k in BODY}


def _scalar(value):
    res = MagicMock()
    res.scalar_one_or_none.return_value = value
    res.scalars.return_value.all.return_value = value if isinstance(value, list) else []
    return res


def _rows(rows):
    res = MagicMock()
    res.all.return_value = rows
    return res


@pytest.fixture
def db_releases(mock_db):
    """Empty table: no name conflicts, no usage."""
    mock_db.execute = AsyncMock(return_value=_scalar(None))
    return mock_db


@pytest.fixture
def used_release(mock_db):
    rel = _release()
    mock_db.get = AsyncMock(return_value=rel)
    mock_db.execute = AsyncMock(side_effect=lambda stmt, *a, **k: _rows([(rel.id, 2)]) if "count" in str(stmt).lower() else _scalar(None))
    return rel


@pytest.fixture
def default_release(mock_db):
    rel = _release(is_default=True)
    mock_db.get = AsyncMock(return_value=rel)
    mock_db.execute = AsyncMock(return_value=_rows([]))
    return rel


@pytest.fixture
def two_releases(mock_db):
    a = _release(name="a", is_default=True)
    b = _release(name="b")
    mock_db.get = AsyncMock(return_value=b)
    mock_db.execute = AsyncMock(return_value=_scalar([a]))
    return a, b


async def test_create_release_fills_sidecar_args_and_warns_on_main(admin_client, db_releases):
    r = await admin_client.post("/api/admin/llmd/releases", json={**BODY, "sidecar_tag": "main", "sidecar_args": None})
    assert r.status_code == 201
    assert r.json()["sidecar_args"][-1] == "--secure-serving=false"
    assert r.json()["warnings"] == ["sidecar"]
    added = db_releases.add.call_args.args[0]
    assert added.created_by
    assert added.updated_by == added.created_by


async def test_create_duplicate_name_conflicts(admin_client, mock_db):
    mock_db.execute = AsyncMock(return_value=_scalar(_release()))
    r = await admin_client.post("/api/admin/llmd/releases", json=BODY)
    assert r.status_code == 409


async def test_blank_tag_and_unknown_feature_set_rejected(admin_client):
    assert (await admin_client.post("/api/admin/llmd/releases", json={**BODY, "epp_tag": " "})).status_code == 422
    assert (await admin_client.post("/api/admin/llmd/releases", json={**BODY, "feature_set": "x"})).status_code == 422


async def test_envoy_fields_all_or_none(admin_client):
    assert (await admin_client.post("/api/admin/llmd/releases", json={**BODY, "envoy_tag": None})).status_code == 422
    assert (await admin_client.post("/api/admin/llmd/releases", json={**BODY, "envoy_repository": None})).status_code == 422


async def test_in_use_release_only_renames(admin_client, used_release):
    ok = await admin_client.put(
        f"/api/admin/llmd/releases/{used_release.id}", json={**_as_body(used_release), "name": "renamed"}
    )
    assert ok.status_code == 200
    assert used_release.name == "renamed"
    bad = await admin_client.put(
        f"/api/admin/llmd/releases/{used_release.id}", json={**_as_body(used_release), "epp_tag": "v9"}
    )
    assert bad.status_code == 409
    assert bad.json()["detail"] == "Release is in use; register a new release to change chart or images"


async def test_unused_release_can_change_images(admin_client, mock_db):
    rel = _release()
    mock_db.get = AsyncMock(return_value=rel)
    mock_db.execute = AsyncMock(return_value=_rows([]))
    r = await admin_client.put(f"/api/admin/llmd/releases/{rel.id}", json={**_as_body(rel), "epp_tag": "v9"})
    assert r.status_code == 200
    assert rel.epp_tag == "v9"


async def test_default_cannot_be_archived(admin_client, default_release):
    r = await admin_client.post(f"/api/admin/llmd/releases/{default_release.id}/archive", json={"archived": True})
    assert r.status_code == 400


async def test_archive_and_unarchive(admin_client, mock_db):
    rel = _release()
    mock_db.get = AsyncMock(return_value=rel)
    mock_db.execute = AsyncMock(return_value=_rows([]))
    r = await admin_client.post(f"/api/admin/llmd/releases/{rel.id}/archive", json={"archived": True})
    assert r.status_code == 200 and rel.archived is True
    r = await admin_client.post(f"/api/admin/llmd/releases/{rel.id}/archive", json={"archived": False})
    assert r.status_code == 200 and rel.archived is False


async def test_set_default_moves_flag(admin_client, two_releases):
    a, b = two_releases
    assert (await admin_client.post(f"/api/admin/llmd/releases/{b.id}/default")).status_code == 200
    assert (a.is_default, b.is_default) == (False, True)


async def test_archived_release_cannot_become_default(admin_client, mock_db):
    rel = _release(archived=True)
    mock_db.get = AsyncMock(return_value=rel)
    mock_db.execute = AsyncMock(return_value=_rows([]))
    assert (await admin_client.post(f"/api/admin/llmd/releases/{rel.id}/default")).status_code == 400


async def test_setting_current_default_is_noop(admin_client, default_release):
    r = await admin_client.post(f"/api/admin/llmd/releases/{default_release.id}/default")
    assert r.status_code == 200
    assert default_release.is_default is True


async def test_list_releases_includes_usage(admin_client, mock_db):
    rel = _release()
    mock_db.execute = AsyncMock(side_effect=[_scalar([rel]), _rows([(rel.id, 3)])])
    r = await admin_client.get("/api/admin/llmd/releases")
    assert r.status_code == 200
    body = r.json()
    assert body[0]["used_by"] == 3 and body[0]["id"] == str(rel.id)


async def test_feature_sets(admin_client):
    body = (await admin_client.get("/api/admin/llmd/feature-sets")).json()
    names = {s["name"] for s in body}
    assert names == {"router-v0.9", "router-v1"}
    v1 = next(s for s in body if s["name"] == "router-v1")
    assert {f["key"] for f in v1["features"]} >= {"precise_prefix_cache", "pd_disagg"}


def test_image_tags_and_resolve_rules():
    rel = _release(epp_tag="v1.1.0", envoy_tag="distroless-v1.40.2", sidecar_tag="v1.1.0")
    assert llmd_releases.image_tags(rel, {"epp": " "}, pd=False) == {"epp": "v1.1.0", "envoy": "distroless-v1.40.2"}
    assert llmd_releases.image_tags(rel, {"sidecar": " v2 "}, pd=True)["sidecar"] == "v2"
    with pytest.raises(ValueError):
        llmd_releases.image_tags(rel, {"sidecar": "x"}, pd=False)
    assert llmd_releases.moving_tags({"epp": "latest", "sidecar": "v1"}) == ["epp"]


def test_images_shape():
    rel = _release()
    out = llmd_releases.images(rel, {"epp": "e1", "envoy": "v3", "sidecar": ""})
    assert out["epp"] == {"registry": "ghcr.io", "repository": "llm-d/llm-d-router", "tag": "e1"}
    assert out["envoy"] == "docker.io/envoyproxy/envoy:v3"
    assert out["sidecar"] == "ghcr.io/llm-d/llm-d-routing-sidecar:v1.1.0"
    no_envoy = _release(envoy_repository=None, envoy_tag=None)
    assert llmd_releases.images(no_envoy, {"epp": "e"})["envoy"] is None


def test_images_keep_an_untagged_reference():
    """Migration 074 keeps an untagged pin's blank tag, so the image string stays as it ran."""
    rel = _release(envoy_repository="mirror/envoy", envoy_tag="", sidecar_repository="registry:5000/sidecar",
                   sidecar_tag="")
    out = llmd_releases.images(rel, llmd_releases.image_tags(rel, None, pd=True))
    assert (out["envoy"], out["sidecar"]) == ("mirror/envoy", "registry:5000/sidecar")
    assert llmd_releases.images(rel, {"sidecar": "v2"})["sidecar"] == "registry:5000/sidecar:v2"
    assert llmd_releases.sidecar(rel, {"sidecar": ""})[0] == "registry:5000/sidecar"


async def test_resolve_archived_release(mock_db):
    rel = _release(archived=True, name="old")
    mock_db.get = AsyncMock(return_value=rel)
    with pytest.raises(HTTPException) as exc:
        await llmd_releases.resolve(mock_db, rel.id, for_new=True)
    assert exc.value.status_code == 400
    assert exc.value.detail == "llm-d release 'old' is archived"
    assert await llmd_releases.resolve(mock_db, str(rel.id), for_new=False) is rel


async def test_resolve_bad_and_missing_ids(mock_db):
    with pytest.raises(HTTPException) as exc:
        await llmd_releases.resolve(mock_db, "not-a-uuid", for_new=True)
    assert (exc.value.status_code, exc.value.detail) == (400, "Unknown llm-d release")
    mock_db.get = AsyncMock(return_value=None)
    with pytest.raises(HTTPException) as exc:
        await llmd_releases.resolve(mock_db, uuid.uuid4(), for_new=True)
    assert (exc.value.status_code, exc.value.detail) == (400, "Unknown llm-d release")


async def test_resolve_none_uses_default(mock_db):
    rel = _release(is_default=True)
    mock_db.execute = AsyncMock(return_value=_scalar(rel))
    assert await llmd_releases.resolve(mock_db, None, for_new=True) is rel
    mock_db.execute = AsyncMock(return_value=_scalar(None))
    with pytest.raises(HTTPException) as exc:
        await llmd_releases.default_release(mock_db)
    assert exc.value.status_code == 503


async def test_usage_counts(mock_db):
    rid = uuid.uuid4()
    mock_db.execute = AsyncMock(return_value=_rows([(rid, 2)]))
    assert await llmd_releases.usage_counts(mock_db) == {rid: 2}


async def test_sidecar_for(mock_db):
    rel = _release()
    mock_db.get = AsyncMock(return_value=rel)
    dep = types.SimpleNamespace(serving_mode="pd", llmd_release_id=rel.id, llmd_image_tags={"sidecar": "v7"})
    assert await llmd_releases.sidecar_for(mock_db, dep) == ("ghcr.io/llm-d/llm-d-routing-sidecar:v7", ["--port=8000"])
    dep.llmd_image_tags = {}
    assert (await llmd_releases.sidecar_for(mock_db, dep))[0].endswith(":v1.1.0")
    dep.serving_mode = "aggregated"
    assert await llmd_releases.sidecar_for(mock_db, dep) == (None, None)
    dep.serving_mode, dep.llmd_release_id = "pd", None
    assert await llmd_releases.sidecar_for(mock_db, dep) == (None, None)



async def test_rename_to_existing_name_conflicts(admin_client, mock_db):
    rel = _release()
    other = _release(name="taken")
    mock_db.get = AsyncMock(return_value=rel)

    def run(stmt, *a, **k):
        return _rows([]) if "count" in str(stmt).lower() else _scalar(other)

    mock_db.execute = AsyncMock(side_effect=run)
    r = await admin_client.put(f"/api/admin/llmd/releases/{rel.id}", json={**_as_body(rel), "name": "taken"})
    assert r.status_code == 409


async def test_create_integrity_error_is_409(admin_client, mock_db):
    from sqlalchemy.exc import IntegrityError

    mock_db.execute = AsyncMock(return_value=_scalar(None))
    mock_db.flush = AsyncMock(side_effect=IntegrityError("x", {}, Exception("dup")))
    r = await admin_client.post("/api/admin/llmd/releases", json=BODY)
    assert r.status_code == 409
    mock_db.rollback.assert_awaited()


async def test_in_use_put_with_default_sidecar_args_is_ok(admin_client, mock_db):
    from app.services import llmd_features

    defaults = list(llmd_features.get("router-v1").default_sidecar_args)
    rel = _release(sidecar_args=defaults)
    mock_db.get = AsyncMock(return_value=rel)
    mock_db.execute = AsyncMock(side_effect=lambda stmt, *a, **k: _rows([(rel.id, 1)]) if "count" in str(stmt).lower() else _scalar(None))
    r = await admin_client.put(
        f"/api/admin/llmd/releases/{rel.id}", json={**_as_body(rel), "sidecar_args": None, "description": "d"}
    )
    assert r.status_code == 200


def test_blank_sidecar_override_without_pd_is_ignored():
    rel = _release()
    assert "sidecar" not in llmd_releases.image_tags(rel, {"sidecar": "  "}, pd=False)


def test_usage_query_covers_deployments_stacks_and_validations():
    sql = str(llmd_releases.usage_query())
    for table in ("custom_model_deployment", "custom_llmd_stack", "custom_recipe_validation"):
        assert table in sql


async def test_usage_counts_add_rows_from_every_table(mock_db):
    only_stack, only_validation, both = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    mock_db.execute = AsyncMock(
        return_value=_rows([(only_stack, 1), (only_validation, 1), (both, 2), (both, 3)])
    )
    counts = await llmd_releases.usage_counts(mock_db)
    assert counts == {only_stack: 1, only_validation: 1, both: 5}


async def test_release_used_only_by_a_stack_or_validation_is_locked(admin_client, mock_db):
    rel = _release()
    mock_db.get = AsyncMock(return_value=rel)
    # One row, as a stack-only or validation-only release yields from the union.
    mock_db.execute = AsyncMock(
        side_effect=lambda stmt, *a, **k: _rows([(rel.id, 1)]) if "count" in str(stmt).lower() else _scalar(None)
    )
    bad = await admin_client.put(f"/api/admin/llmd/releases/{rel.id}", json={**_as_body(rel), "chart_version": "v9"})
    assert bad.status_code == 409
    ok = await admin_client.put(f"/api/admin/llmd/releases/{rel.id}", json={**_as_body(rel), "description": "d"})
    assert ok.status_code == 200
    assert ok.json()["used_by"] == 1

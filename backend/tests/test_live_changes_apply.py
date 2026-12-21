"""An apply never overwrites engine changes made in the cluster, and keeps the cluster's replica counts."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from kubernetes_asyncio.client.exceptions import ApiException

from app.api import model_deployments as deployments
from app.api import serving_access
from app.services import live_changes as lc
from app.services.model_deployment_manifests import LABEL_OWNER, LEGACY_OWNER, OWNER, k8s_resource_names, owner_of
from tests.test_deployment_reapply import _patches, _recipe, _row
from tests.test_live_changes import live_state, pd_row
from tests.test_storage_recipes_deployments import _k8s, _refresh, _result

STORED = {"basis": "applied", "live_hash": "abcd", "detected_at": "t", "pools": {"main": {}}}


def _cluster(dep, **edits):
    """A K8s fake whose live Deployment is ``dep`` as rendered now, edited as given."""
    k8s = _k8s()
    k8s.read_deployment = AsyncMock(return_value=live_state(dep, **edits))
    return k8s


def _serving(mock_db, dep):
    mock_db.execute = AsyncMock(return_value=_result(dep))
    mock_db.refresh = AsyncMock(side_effect=_refresh)


def _sent(k8s, name=None):
    manifests = [m for m in k8s.create_or_patch.await_args.args[1] if m["kind"] == "Deployment"]
    return next(m for m in manifests if name is None or m["metadata"]["name"] == name)


async def _put(client_for_user, user, k8s, dep, body):
    a, b, c, d = _patches(k8s)
    with a, b, c, d:
        async with client_for_user(user) as client:
            return await client.put(f"/api/model-deployments/{dep.id}", json=body)


# ─── refusing to overwrite ────────────────────────────────────────────────────


async def test_put_is_refused_while_the_cluster_has_changes(client_for_user, super_user, mock_db):
    dep = _row()
    _serving(mock_db, dep)
    k8s = _cluster(dep, image="vllm:hotfix")
    resp = await _put(client_for_user, super_user, k8s, dep, {"image": "vllm:v1.0"})
    assert resp.status_code == 409, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "live_changes" and detail["pools"]["main"]["image"]["cluster"] == "vllm:hotfix"
    k8s.create_or_patch.assert_not_awaited()
    assert dep.image == "vllm/vllm-openai:v0.9" and dep.status == "Ready"  # refused before the row was touched


@pytest.mark.usefixtures("no_llmd_conversion")
async def test_put_with_discard_replaces(client_for_user, super_user, mock_db):
    dep = _row(live_changes=STORED)
    _serving(mock_db, dep)
    k8s = _cluster(dep, image="vllm:hotfix")
    body = {"image": "vllm:v1.0", "discard_live_changes": True}
    resp = await _put(client_for_user, super_user, k8s, dep, body)
    assert resp.status_code == 200, resp.text
    k8s.create_or_patch.assert_awaited_once()
    assert _sent(k8s)["spec"]["template"]["spec"]["containers"][0]["image"] == "vllm:v1.0"
    assert resp.json()["live_changes"] is None and "discard_live_changes" not in vars(dep)


@pytest.mark.usefixtures("no_llmd_conversion")
async def test_an_apply_clears_a_stored_change_the_cluster_no_longer_has(client_for_user, super_user, mock_db):
    dep = _row(live_changes=STORED)
    _serving(mock_db, dep)
    resp = await _put(client_for_user, super_user, _cluster(dep), dep, {"image": "vllm:v1.0"})
    assert resp.status_code == 200, resp.text
    assert dep.live_changes is None


async def test_recipe_reapply_is_refused_with_pools(client_for_user, super_user, mock_db):
    """The path MCP recovery uses: a super user is told what changed."""
    dep = _row()
    _serving(mock_db, dep)
    mock_db.get = AsyncMock(return_value=_recipe(runtime=None))
    k8s = _cluster(dep, image="vllm:hotfix")
    a, b, c, d = _patches(k8s)
    with a, b, c, d:
        async with client_for_user(super_user) as client:
            resp = await client.post(f"/api/model-deployments/{dep.id}/reapply", json={})
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["pools"]["main"]["image"]["cluster"] == "vllm:hotfix"
    k8s.create_or_patch.assert_not_awaited()


async def test_team_reapply_conflict_carries_no_values(super_user, mock_db):
    dep = _row()
    mock_db.refresh = AsyncMock(side_effect=_refresh)
    k8s = _cluster(dep, image="vllm:hotfix")
    a, b, c, d = _patches(k8s)
    with (
        a, b, c, d,
        patch.object(deployments, "_recipe_for", AsyncMock(return_value=_recipe(runtime=None))),
        patch.object(serving_access, "check_owned_router_scope", AsyncMock()),
        patch.object(deployments, "load_deployment_copy", AsyncMock(return_value={})),
        pytest.raises(HTTPException) as refused,
    ):  # fmt: skip
        body = serving_access.OperatorReapply(recipe_id=dep.recipe_id)
        await serving_access.team_reapply(body, dep=dep, user=super_user, db=mock_db, litellm=MagicMock())
    detail = refused.value.detail
    assert refused.value.status_code == 409 and detail["code"] == "live_changes"
    assert "pools" not in detail and "vllm:hotfix" not in str(detail)
    k8s.create_or_patch.assert_not_awaited()


async def test_discard_refuses_a_change_the_admin_did_not_see(super_user, mock_db):
    dep = _row()
    mock_db.refresh = AsyncMock(side_effect=_refresh)
    k8s = _cluster(dep, image="vllm:hotfix")
    a, b, c, d = _patches(k8s)
    with a, b, c, d, pytest.raises(HTTPException) as refused:
        await deployments._apply_update(
            mock_db, k8s, MagicMock(), dep, {}, super_user, discard_live_changes=True, seen_live_hash="another"
        )
    assert refused.value.status_code == 409 and refused.value.detail["code"] == "live_changes_moved"
    k8s.create_or_patch.assert_not_awaited()


async def test_a_cluster_that_cannot_be_read_is_never_overwritten(client_for_user, super_user, mock_db):
    dep = _row()
    _serving(mock_db, dep)
    k8s = _k8s()
    k8s.read_deployment = AsyncMock(side_effect=ApiException(status=500, reason="boom"))
    resp = await _put(client_for_user, super_user, k8s, dep, {"image": "vllm:v1.0"})
    assert resp.status_code == 502, resp.text
    k8s.create_or_patch.assert_not_awaited()


@pytest.mark.usefixtures("no_llmd_conversion")
async def test_an_edit_made_after_the_check_is_refused_by_the_api_server(client_for_user, super_user, mock_db):
    """The replace carries the version the check read, so Kubernetes answers 409 to a later edit."""
    dep = _row()
    _serving(mock_db, dep)
    k8s = _cluster(dep)
    k8s.create_or_patch = AsyncMock(side_effect=ApiException(status=409, reason="Conflict"))
    resp = await _put(client_for_user, super_user, k8s, dep, {"image": "vllm:v1.0"})
    assert resp.status_code == 409 and "conflict" in resp.json()["detail"].lower()
    assert k8s.create_or_patch.await_args.kwargs["resource_versions"] == {k8s_resource_names(dep)["deployment"]: "41"}


# ─── replica counts ───────────────────────────────────────────────────────────


@pytest.mark.usefixtures("no_llmd_conversion")
async def test_replace_keeps_the_cluster_replica_count(client_for_user, super_user, mock_db):
    dep = _row(replicas=2)
    _serving(mock_db, dep)
    k8s = _cluster(dep, replicas=3)
    resp = await _put(client_for_user, super_user, k8s, dep, {"image": "vllm:v1.0"})
    assert resp.status_code == 200, resp.text
    assert _sent(k8s)["spec"]["replicas"] == 3 and resp.json()["replicas"] == 3
    assert k8s.create_or_patch.await_args.kwargs["resource_versions"] == {k8s_resource_names(dep)["deployment"]: "41"}


@pytest.mark.usefixtures("no_llmd_conversion")
async def test_explicit_replicas_win(client_for_user, super_user, mock_db):
    dep = _row(replicas=2)
    _serving(mock_db, dep)
    k8s = _cluster(dep, replicas=3)
    resp = await _put(client_for_user, super_user, k8s, dep, {"replicas": 4})
    assert resp.status_code == 200, resp.text
    assert _sent(k8s)["spec"]["replicas"] == 4 and resp.json()["replicas"] == 4


@pytest.mark.usefixtures("no_llmd_conversion")
async def test_the_rollout_guard_judges_the_cluster_count(client_for_user, super_user, mock_db):
    """Scaled to one pod in the cluster: a replace rollout would take the only pod down."""
    dep = _row(replicas=2, runtime={"rollout": "replace"})
    _serving(mock_db, dep)
    k8s = _cluster(dep, replicas=1)
    resp = await _put(client_for_user, super_user, k8s, dep, {"image": "vllm:v1.0"})
    assert resp.status_code == 400 and "needs at least 2 replicas" in resp.text
    k8s.create_or_patch.assert_not_awaited()


async def test_pd_reapply_keeps_each_pool_count(super_user, mock_db):
    dep = pd_row()
    mock_db.refresh = AsyncMock(side_effect=_refresh)
    names = lc.pool_deployments(dep)
    live = {
        names["prefill"]: live_state(dep, pool="prefill"),
        names["decode"]: live_state(dep, pool="decode", replicas=4),
    }
    k8s = _k8s()
    k8s.read_deployment = AsyncMock(side_effect=lambda ns, name: live[name])
    a, b, c, d = _patches(k8s)
    with a, b, c, d:
        await deployments._apply_update(mock_db, k8s, MagicMock(), dep, {}, super_user)
    assert _sent(k8s, names["decode"])["spec"]["replicas"] == 4 and dep.pd_config["decode"]["replicas"] == 4
    assert _sent(k8s, names["prefill"])["spec"]["replicas"] == 2 and dep.pd_config["prefill"]["replicas"] == 2
    assert k8s.create_or_patch.await_args.kwargs["resource_versions"] == {name: "41" for name in names.values()}


# ─── the selector's owner ─────────────────────────────────────────────────────


def test_owner_follows_the_live_deployment():
    assert owner_of({"labels": {LABEL_OWNER: LEGACY_OWNER}}) == LEGACY_OWNER
    assert owner_of({"labels": {LABEL_OWNER: "someone-else"}}) == OWNER
    assert owner_of({"labels": {}}) == OWNER and owner_of(None) == OWNER


# ─── discarding ───────────────────────────────────────────────────────────────


async def _discard(client_for_user, user, k8s, dep, live_hash):
    a, b, c, d = _patches(k8s)
    with a, b, c, d, patch("app.api.model_deployments.reconcile_deployments._record_event", AsyncMock()) as event:
        async with client_for_user(user) as client:
            resp = await client.post(
                f"/api/model-deployments/{dep.id}/live-changes/discard", json={"live_hash": live_hash}
            )
    return resp, event


async def test_discard_replaces_with_the_portal_values(client_for_user, super_user, mock_db):
    dep = _row(live_changes=STORED)
    _serving(mock_db, dep)
    state = live_state(dep, image="vllm:hotfix", replicas=3)
    k8s = _k8s()
    k8s.read_deployment = AsyncMock(return_value=state)
    seen = lc.detect(dep, {"main": state})["live_hash"]
    resp, event = await _discard(client_for_user, super_user, k8s, dep, seen)
    assert resp.status_code == 200, resp.text
    sent = _sent(k8s)
    assert sent["spec"]["template"]["spec"]["containers"][0]["image"] == "vllm/vllm-openai:v0.9"
    assert sent["spec"]["replicas"] == 3  # the engine goes back, the cluster's count stays
    assert dep.live_changes is None and resp.json()["status"] == "Updating"
    kind, severity, message = event.await_args.args[2], event.await_args.args[3], event.await_args.args[6]
    assert (kind, severity) == ("LiveChangesDiscarded", "info")
    assert message == f"Discarded by {super_user.user_id}: main: image"


async def test_discard_with_a_hash_the_admin_did_not_see_is_refused(client_for_user, super_user, mock_db):
    dep = _row(live_changes=STORED)
    _serving(mock_db, dep)
    for k8s in (_cluster(dep, image="vllm:hotfix"), _cluster(dep)):  # another change, and none left
        resp, event = await _discard(client_for_user, super_user, k8s, dep, "another")
        assert resp.status_code == 409 and resp.json()["detail"]["code"] == "live_changes_moved"
        k8s.create_or_patch.assert_not_awaited()
        event.assert_not_awaited()


@pytest.mark.usefixtures("no_llmd_conversion")
async def test_a_put_that_discards_is_recorded_too(client_for_user, super_user, mock_db):
    dep = _row()
    _serving(mock_db, dep)
    k8s = _cluster(dep, image="vllm:hotfix")
    a, b, c, d = _patches(k8s)
    with a, b, c, d, patch("app.api.model_deployments.reconcile_deployments._record_event", AsyncMock()) as event:
        async with client_for_user(super_user) as client:
            resp = await client.put(f"/api/model-deployments/{dep.id}", json={"discard_live_changes": True})
    assert resp.status_code == 200, resp.text
    assert event.await_args.args[2] == "LiveChangesDiscarded"

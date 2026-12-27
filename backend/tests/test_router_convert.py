"""Moving a running single-pool deployment without a router onto llm-d, in two steps.

A convert (the button, an edit save or a recipe re-apply) records the router, the release and
the tags and applies the router stack without its Ingress: the model's Ingress keeps the
traffic. The reconciler swaps the two Ingresses once the router is Synced and Healthy.
"""

import uuid
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

from app.api import serving_access
from app.api.model_deployments import NOT_CONVERTED, PODS_PREDATE_LLMD_LABELS, SERVING_CHANGE_GUIDANCE
from app.db.models.custom_llmd_stack import CustomLlmdStack
from app.jobs import reconcile_deployments
from app.mcp import serving as mcp_serving
from app.services import aggregated_router, llmd_features, llmd_releases, llmd_stacks
from app.services.litellm_registration import ingress_api_base, registration
from app.services.llmd_manifests import llmd_ingress_name
from app.services.model_deployment_manifests import (
    LABEL_LLMD_MODEL,
    LABEL_OWNER,
    LEGACY_OWNER,
    build_ingress,
    k8s_resource_names,
)
from app.services.serving_names import model_label
from tests.test_deploy_llmd_release import _register, _release, _router_recipe
from tests.test_deployment_reapply import _recipe, _row
from tests.test_storage_recipes_deployments import _phases, _refresh, _resolved, _result

PRECISE = {"features": {"prefix_cache": {}, "precise_prefix_cache": {"block_size": 64}}}
NO_HIT_LRU = {"features": {"load_balance": {}, "prefix_cache": {"no_hit_lru": True}}}
# A router only the v0.9 feature set runs: the default release (router-v1) cannot.
V09_ONLY = {
    "features": {"load_balance": {}, "prefix_cache": {}},
    "advanced": {
        "feature_set": "router-v0.9",
        "epp_config": "apiVersion: llm-d.ai/v1alpha1\nkind: EndpointPickerConfig\nplugins: []\n",
    },
}
SYNCED = {"sync_status": "Synced", "health_status": "Healthy"}


def _labelled(model_name="llama", **kw):
    """A read of the model Deployment whose pod template carries the label the router selects by."""
    return {"labels": {}, "template_labels": {LABEL_LLMD_MODEL: model_label(model_name)}, **kw}


def _observed(dep, **kw):
    """The reconciler's read of the model Deployment: a complete rollout of pods the router selects."""
    return {
        "ready": 2, "desired": 2, "available": 2, "updated": 2, "total": 2, "generation": 3,
        "observed_generation": 3, "conditions": [], **_labelled(dep.model_name), **kw,
    }


async def _cutover(db, dep, status="Ready", **observed):
    """The cutover as a pass that classified the model pods ``status`` runs it."""
    await reconcile_deployments._cutover_router(db, dep, status, _observed(dep, **observed))


@pytest.fixture
def argo_mock():
    """The Argo CD control plane: the real ``apply_stack``/``delete_stack`` reach it."""
    argo = MagicMock()
    argo.apply_application = AsyncMock()
    argo.delete_application = AsyncMock()
    return argo


@pytest.fixture(autouse=True)
def k8s_mock(mock_db, db_rows, argo_mock):
    """The target cluster: model manifests, Ingresses and deletes, for the API, llm-d stacks and the reconciler."""
    mock_db.execute = AsyncMock(return_value=_result(None))
    async def refresh(row, *a, **kw):
        await _refresh(row)

    mock_db.refresh = AsyncMock(side_effect=refresh)
    mock_db.scalar = AsyncMock(return_value=None)  # no other stack holds the router's name
    k8s = MagicMock()
    k8s.create_or_patch = AsyncMock()
    k8s.delete = AsyncMock()
    k8s.read_deployment = AsyncMock(return_value=_labelled())  # pods relabelled by an apply since e1d791c
    cluster = AsyncMock(return_value=k8s)
    placement = AsyncMock(return_value=(argo_mock, "argocd", "https://kubernetes.default.svc"))
    with (
        patch("app.api.model_deployments.k8s_for_cluster", cluster),
        patch("app.services.llmd_stacks.k8s_for_cluster", cluster),
        patch("app.jobs.reconcile_deployments.k8s_for_cluster", cluster),
        patch("app.services.llmd_stacks.argocd_placement_for", placement),
        patch("app.api.model_deployments.resolve_entries", AsyncMock(side_effect=_resolved)),
        _phases({}),
        patch("app.api.model_deployments.resolve_gpu_type", AsyncMock(return_value=(None, None))),
        patch.object(reconcile_deployments, "send_deployment_event_notification", AsyncMock(return_value=False)),
    ):
        yield k8s


@pytest.fixture
def db(mock_db):
    return mock_db


@pytest.fixture
def live_status():
    with patch.object(llmd_stacks, "live_status", AsyncMock()) as status:
        yield status


def _legacy(mock_db, **kw):
    """A running single-pool deployment without an llm-d router (migration 074's default features)."""
    dep = _row(**{
        "router": llmd_features.default_router("aggregated", "router-v1"), "llmd_release_id": None,
        "llmd_image_tags": None, "router_cutover_pending": False, "router_apply_error": None, **kw,
    })
    mock_db.execute = AsyncMock(return_value=_result(dep))
    return dep


def _routed(db_rows, mock_db, release, *, pending, **kw):
    """A deployment with its router stack; ``pending`` while the model's Ingress still serves."""
    dep = _row(
        recipe_id=None, router=llmd_features.default_router("aggregated", release.feature_set),
        llmd_release_id=release.id, llmd_image_tags=llmd_releases.image_tags(release, None, pd=False),
        router_cutover_pending=pending, router_apply_error=None, **kw,
    )
    stack = aggregated_router.stack_for(dep, release)
    stack.id = uuid.uuid4()
    db_rows[(CustomLlmdStack, stack.id)] = stack
    dep.router_stack_id, dep.router_stack_created = stack.id, True
    mock_db.execute = AsyncMock(return_value=_result(dep))
    return dep


@pytest.fixture
def legacy_dep(db_rows, mock_db, default_release_v11):
    recipe = _router_recipe(db_rows, llmd_features.default_router("aggregated", "router-v1"))
    return _legacy(mock_db, recipe_id=recipe.id)


@pytest.fixture
def legacy_dep_with_precise_recipe(db_rows, mock_db, default_release_v11):
    return _legacy(mock_db, recipe_id=_router_recipe(db_rows, PRECISE).id)


@pytest.fixture
def legacy_dep_without_recipe(mock_db, default_release_v11):
    return _legacy(mock_db, recipe_id=None)


@pytest.fixture
def pd_dep(mock_db, default_release_v11):
    dep = _row(
        serving_mode="pd", pd_config={"prefill": {"replicas": 1}, "decode": {"replicas": 1}},
        router=llmd_features.default_router("pd", "router-v1"), llmd_release_id=default_release_v11.id,
        llmd_image_tags=llmd_releases.image_tags(default_release_v11, None, pd=True), router_cutover_pending=False,
    )
    mock_db.execute = AsyncMock(return_value=_result(dep))
    return dep


@pytest.fixture
def pending_dep(db_rows, mock_db, default_release_v11):
    return _routed(db_rows, mock_db, default_release_v11, pending=True)


@pytest.fixture
def routed_dep(db_rows, mock_db, default_release_v11):
    return _routed(db_rows, mock_db, default_release_v11, pending=False)


@pytest.fixture
def release_v10(db_rows):
    return _register(db_rows, _release(
        name="v1.0.0", chart_version="v1.0.0", epp_tag="v1.0.0", envoy_tag="distroless-v1.33.2", sidecar_tag="v1.0.0",
    ))


@pytest.fixture
def release_v09(db_rows):
    return _register(db_rows, _release(
        name="v0.9.0", chart_version="v0.9.0", feature_set="router-v0.9", epp_tag="v0.9.0",
        envoy_tag="distroless-v1.33.2", sidecar_tag="v0.9.0",
    ))


def _convert(client, dep, body=None):
    return client.post(f"/api/model-deployments/{dep.id}/router/convert", json=body or {})


def _ingresses(k8s):
    return [o for call in k8s.create_or_patch.await_args_list for o in call.args[1] if o["kind"] == "Ingress"]


def _events(db):
    return [a.args[0] for a in db.add.call_args_list if getattr(a.args[0], "event_type", None)]


def _stack_of(db_rows, dep):
    return next(row for (model, key), row in db_rows.items() if model is CustomLlmdStack and key == dep.router_stack_id)


def _added_stack(db):
    """The router stack a convert created (the mock session only records ``add``)."""
    return next(a.args[0] for a in db.add.call_args_list if isinstance(a.args[0], CustomLlmdStack))


# ─── the brief ────────────────────────────────────────────────────────────────


async def test_convert_creates_stack_without_touching_ingress(admin_client, legacy_dep, k8s_mock, argo_mock):
    r = await admin_client.post(f"/api/model-deployments/{legacy_dep.id}/router/convert", json={})
    assert r.status_code == 200 and r.json()["router_cutover_pending"] is True
    argo_mock.apply_application.assert_awaited()
    assert not any(o["kind"] == "Ingress" for call in k8s_mock.create_or_patch.await_args_list for o in call.args[1])


async def test_convert_twice_conflicts(admin_client, legacy_dep):
    await admin_client.post(f"/api/model-deployments/{legacy_dep.id}/router/convert", json={})
    assert (
        await admin_client.post(f"/api/model-deployments/{legacy_dep.id}/router/convert", json={})
    ).status_code == 409


async def test_convert_refused_for_precise_recipe(admin_client, legacy_dep_with_precise_recipe):
    r = await admin_client.post(f"/api/model-deployments/{legacy_dep_with_precise_recipe.id}/router/convert", json={})
    assert r.status_code == 400 and "reapply" in r.text


async def test_convert_refused_for_pd(admin_client, pd_dep):
    assert (await admin_client.post(f"/api/model-deployments/{pd_dep.id}/router/convert", json={})).status_code == 400


async def test_cutover_waits_for_healthy(db, pending_dep, k8s_mock, live_status):
    live_status.return_value = {"sync_status": "OutOfSync", "health_status": "Progressing"}
    await _cutover(db, pending_dep)
    k8s_mock.delete.assert_not_awaited()
    assert pending_dep.router_cutover_pending is True


async def test_cutover_swaps_ingress(db, pending_dep, k8s_mock, live_status):
    live_status.return_value = SYNCED
    await _cutover(db, pending_dep)
    k8s_mock.delete.assert_awaited_once()
    assert pending_dep.router_cutover_pending is False


async def test_cutover_failure_restores_model_ingress(db, pending_dep, k8s_mock, live_status):
    live_status.return_value = SYNCED
    k8s_mock.create_or_patch.side_effect = [RuntimeError("boom"), None]
    await _cutover(db, pending_dep)
    restored = k8s_mock.create_or_patch.await_args_list[-1].args[1]
    assert (
        restored[0]["kind"] == "Ingress"
        and restored[0]["metadata"]["name"] == build_ingress(pending_dep)["metadata"]["name"]
    )
    assert pending_dep.router_apply_error and pending_dep.router_cutover_pending is True


async def test_edit_save_of_recipeless_legacy_dep_converts(
    admin_client, legacy_dep_without_recipe, default_release_v11, k8s_mock
):
    r = await admin_client.put(f"/api/model-deployments/{legacy_dep_without_recipe.id}", json={"replicas": 2})
    assert r.status_code == 200
    body = r.json()
    assert body["router_cutover_pending"] is True and body["llmd_release_id"] == str(default_release_v11.id)
    assert body["router"]["features"].keys() == {"load_balance", "prefix_cache"}
    applied = k8s_mock.create_or_patch.await_args_list[0].args[1]
    assert any(o["kind"] == "Ingress" for o in applied)  # 리컨실러가 바꾸기 전까지 모델 Ingress가 남는다


async def test_delete_during_cutover_removes_both_ingresses(admin_client, pending_dep, k8s_mock):
    r = await admin_client.delete(f"/api/model-deployments/{pending_dep.id}")
    assert r.status_code in (200, 204)
    names = {n for call in k8s_mock.delete.await_args_list for n in call.args[1].values()}
    assert build_ingress(pending_dep)["metadata"]["name"] in names


# ─── ruling 1: the router, the release and the tags ───────────────────────────


async def test_convert_copies_the_recipes_current_router(admin_client, db_rows, mock_db, default_release_v11):
    dep = _legacy(mock_db, recipe_id=_router_recipe(db_rows, NO_HIT_LRU).id)
    r = await _convert(admin_client, dep)
    assert r.status_code == 200, r.text
    assert dep.router["features"]["prefix_cache"]["no_hit_lru"] is True
    assert dep.router == llmd_features.normalize_router(
        NO_HIT_LRU, mode="aggregated", engine="vllm", feature_set="router-v1"
    )
    assert dep.llmd_release_id == default_release_v11.id
    assert dep.llmd_image_tags == {"epp": "v1.1.0", "envoy": "distroless-v1.40.2"}
    stack = _added_stack(mock_db)
    assert dep.router_stack_id == stack.id and stack.llmd_release_id == default_release_v11.id
    assert "no-hit-lru-scorer" in stack.values_snapshot["router"]["epp"]["pluginsCustomConfig"]["epp-config.yaml"]


async def test_convert_with_a_deleted_recipe_uses_the_default_features(admin_client, mock_db, default_release_v11):
    mock_db.get.return_value = None  # the recipe row is gone
    dep = _legacy(mock_db, recipe_id=uuid.uuid4(), router=None)
    r = await _convert(admin_client, dep)
    assert r.status_code == 200, r.text
    assert dep.router == llmd_features.default_router("aggregated", "router-v1")


async def test_convert_uses_the_chosen_release_and_tags(admin_client, legacy_dep, release_v10, argo_mock):
    r = await _convert(
        admin_client, legacy_dep, {"llmd_release_id": str(release_v10.id), "llmd_image_tags": {"epp": "mirror"}}
    )
    assert r.status_code == 200, r.text
    assert legacy_dep.llmd_release_id == release_v10.id
    assert legacy_dep.llmd_image_tags == {"epp": "mirror", "envoy": "distroless-v1.33.2"}
    application = argo_mock.apply_application.await_args.args[1]
    assert application["spec"]["source"]["targetRevision"] == "v1.0.0"


async def test_convert_refuses_an_archived_release(admin_client, db_rows, legacy_dep, argo_mock):
    archived = _register(db_rows, _release(name="old", archived=True))
    r = await _convert(admin_client, legacy_dep, {"llmd_release_id": str(archived.id)})
    assert r.status_code == 400 and "archived" in r.text
    argo_mock.apply_application.assert_not_awaited()
    assert legacy_dep.llmd_release_id is None


async def test_convert_refuses_a_router_the_release_cannot_run(
    admin_client, legacy_dep_with_precise_recipe, release_v09, argo_mock
):
    r = await _convert(admin_client, legacy_dep_with_precise_recipe, {"llmd_release_id": str(release_v09.id)})
    assert r.status_code == 400 and "precise_prefix_cache" in r.text and "router-v0.9" in r.text
    argo_mock.apply_application.assert_not_awaited()


async def test_convert_refuses_a_sidecar_tag(admin_client, legacy_dep, argo_mock):
    r = await _convert(admin_client, legacy_dep, {"llmd_image_tags": {"sidecar": "v1"}})
    assert r.status_code == 400
    argo_mock.apply_application.assert_not_awaited()


async def test_convert_records_an_event(admin_client, legacy_dep, mock_db):
    await _convert(admin_client, legacy_dep)
    assert [e.event_type for e in _events(mock_db)] == ["RouterConversionStarted"]


# ─── ruling 2: who can convert ────────────────────────────────────────────────


async def test_convert_conflicts_for_a_routed_deployment(admin_client, routed_dep, argo_mock):
    assert (await _convert(admin_client, routed_dep)).status_code == 409
    argo_mock.apply_application.assert_not_awaited()


async def test_convert_conflicts_while_a_cutover_is_pending(admin_client, pending_dep):
    assert (await _convert(admin_client, pending_dep)).status_code == 409


# ─── ruling 3: edit save and recipe re-apply ──────────────────────────────────


async def test_edit_save_converts_with_the_recipes_router(
    admin_client, db_rows, mock_db, default_release_v11, k8s_mock
):
    dep = _legacy(mock_db, recipe_id=_router_recipe(db_rows, NO_HIT_LRU).id)
    r = await admin_client.put(f"/api/model-deployments/{dep.id}", json={"replicas": 2})
    assert r.status_code == 200, r.text
    assert r.json()["router"]["features"]["prefix_cache"]["no_hit_lru"] is True
    assert [o["metadata"]["name"] for o in _ingresses(k8s_mock)] == [build_ingress(dep)["metadata"]["name"]]


async def test_converting_edit_keeps_the_litellm_entry(admin_client, legacy_dep, mock_litellm):
    legacy_dep.litellm_model_id = "m-1"
    mock_litellm.delete_model = AsyncMock()
    r = await admin_client.put(f"/api/model-deployments/{legacy_dep.id}", json={"replicas": 2})
    assert r.status_code == 200, r.text
    assert legacy_dep.router_cutover_pending is True and legacy_dep.litellm_model_id == "m-1"
    mock_litellm.delete_model.assert_not_awaited()  # same host and path: LiteLLM keeps its entry


async def test_discarding_live_changes_does_not_convert(admin_client, legacy_dep, argo_mock):
    with patch("app.api.model_deployments.live_changes.detect", return_value={"live_hash": "h", "pools": {}}):
        with patch("app.api.model_deployments.live_changes.summary", return_value="image"):
            r = await admin_client.post(
                f"/api/model-deployments/{legacy_dep.id}/live-changes/discard", json={"live_hash": "h"}
            )
    assert r.status_code == 200, r.text
    assert legacy_dep.router_cutover_pending is False and legacy_dep.llmd_release_id is None
    argo_mock.apply_application.assert_not_awaited()


async def test_edit_save_takes_the_release_and_tags_it_names(admin_client, legacy_dep, release_v10):
    r = await admin_client.put(
        f"/api/model-deployments/{legacy_dep.id}",
        json={"replicas": 2, "llmd_release_id": str(release_v10.id), "llmd_image_tags": {"epp": "mirror"}},
    )
    assert r.status_code == 200, r.text
    assert legacy_dep.llmd_release_id == release_v10.id and legacy_dep.llmd_image_tags["epp"] == "mirror"


async def test_edit_save_with_a_serving_change_recipe_does_not_convert(
    admin_client, legacy_dep_with_precise_recipe, argo_mock, k8s_mock
):
    dep = legacy_dep_with_precise_recipe
    r = await admin_client.put(f"/api/model-deployments/{dep.id}", json={"replicas": 2})
    assert r.status_code == 200, r.text
    body = r.json()
    assert SERVING_CHANGE_GUIDANCE in body["warnings"]
    assert body["router_cutover_pending"] is False and body["llmd_release_id"] is None
    argo_mock.apply_application.assert_not_awaited()
    k8s_mock.create_or_patch.assert_awaited_once()  # the edit itself is applied


async def test_edit_save_with_an_unfit_router_is_refused_before_the_rollout(
    admin_client, legacy_dep_with_precise_recipe, release_v09, k8s_mock
):
    r = await admin_client.put(
        f"/api/model-deployments/{legacy_dep_with_precise_recipe.id}",
        json={"replicas": 2, "llmd_release_id": str(release_v09.id)},
    )
    assert r.status_code == 400 and "precise_prefix_cache" in r.text
    k8s_mock.create_or_patch.assert_not_awaited()
    assert legacy_dep_with_precise_recipe.llmd_release_id is None


async def test_reapply_of_a_serving_change_recipe_converts_in_the_same_rollout(
    admin_client, db_rows, legacy_dep, argo_mock, k8s_mock
):
    recipe = _router_recipe(db_rows, PRECISE)  # saved without the vLLM values the feature needs
    r = await admin_client.post(f"/api/model-deployments/{legacy_dep.id}/reapply", json={"recipe_id": str(recipe.id)})
    assert r.status_code == 200, r.text
    assert r.json()["router_cutover_pending"] is True
    assert "precise_prefix_cache" in legacy_dep.router["features"]
    k8s_mock.create_or_patch.assert_awaited_once()  # one rollout carries the serving changes
    applied = k8s_mock.create_or_patch.await_args.args[1]
    container = next(o for o in applied if o["kind"] == "Deployment")["spec"]["template"]["spec"]["containers"][0]
    assert "--enable-scale-out" in container["args"] and "--block-size" in container["args"]
    assert {p["containerPort"] for p in container["ports"]} >= {5556, 5559}
    assert any(o["kind"] == "Ingress" for o in applied)  # the model Ingress stays until the cutover
    argo_mock.apply_application.assert_awaited_once()


async def test_reapply_converts_a_legacy_deployment(admin_client, db_rows, legacy_dep, argo_mock):
    recipe = _router_recipe(db_rows, NO_HIT_LRU)
    r = await admin_client.post(f"/api/model-deployments/{legacy_dep.id}/reapply", json={"recipe_id": str(recipe.id)})
    assert r.status_code == 200, r.text
    assert legacy_dep.router_cutover_pending is True
    assert legacy_dep.router["features"]["prefix_cache"]["no_hit_lru"] is True
    argo_mock.apply_application.assert_awaited_once()


async def test_recipe_diff_shows_the_router_a_reapply_would_create(admin_client, db_rows, legacy_dep):
    recipe = _router_recipe(db_rows, NO_HIT_LRU)
    r = await admin_client.get(f"/api/model-deployments/{legacy_dep.id}/recipe-diff?recipe_id={recipe.id}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rollout"]["blocked"] is None and body["reregister"] is False
    values = next(m for m in body["manifests"] if m["kind"] == "values.yaml")
    assert "no-hit-lru-scorer" in str(values) and values["changed"]
    ingresses = [m for m in body["manifests"] if m["kind"] == "Ingress"]
    assert [(m["name"], m["changed"]) for m in ingresses] == [(build_ingress(legacy_dep)["metadata"]["name"], 0)]
    router = next(c for c in body["changes"] if c["field"] == "router")
    assert router["proposed"]["features"]["prefix_cache"]["no_hit_lru"] is True


async def test_recipe_diff_shows_the_serving_changes_of_a_converting_reapply(admin_client, db_rows, legacy_dep):
    recipe = _router_recipe(db_rows, PRECISE)  # saved without the vLLM values the feature needs
    r = await admin_client.get(f"/api/model-deployments/{legacy_dep.id}/recipe-diff?recipe_id={recipe.id}")
    assert r.status_code == 200, r.text
    body = r.json()
    engine_args = next(c for c in body["changes"] if c["field"] == "engine_args")
    assert engine_args["proposed"]["enable-scale-out"] is True and engine_args["proposed"]["block-size"] == 64
    deployment = next(m for m in body["manifests"] if m["kind"] == "Deployment")
    assert "--enable-scale-out" in str(deployment)


async def test_recipe_diff_warns_that_a_router_the_default_release_cannot_run_is_not_converted(
    admin_client, db_rows, legacy_dep
):
    recipe = _router_recipe(db_rows, V09_ONLY)
    r = await admin_client.get(f"/api/model-deployments/{legacy_dep.id}/recipe-diff?recipe_id={recipe.id}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rollout"]["blocked"] is None  # the re-apply goes on, without the conversion
    assert [w for w in body["warnings"] if w.startswith(NOT_CONVERTED) and "router-v0.9" in w]
    assert not [m for m in body["manifests"] if m["kind"] == "values.yaml"]


async def test_plain_edit_while_pending_keeps_the_router_ingress_out(admin_client, pending_dep, k8s_mock, argo_mock):
    r = await admin_client.put(f"/api/model-deployments/{pending_dep.id}", json={"replicas": 2})
    assert r.status_code == 200, r.text
    assert [o["metadata"]["name"] for o in _ingresses(k8s_mock)] == [build_ingress(pending_dep)["metadata"]["name"]]
    argo_mock.apply_application.assert_awaited_once()


# ─── ruling 4: status and registration while pending ──────────────────────────


def _reconcile_env(monkeypatch, mock_db, dep):
    """LiteLLM and the cluster's reads for a pass over ``dep``: its pods Ready, rolled out and labelled."""
    monkeypatch.setattr(reconcile_deployments, "_ensure_catalog", AsyncMock())
    mock_db.refresh = AsyncMock()  # _still_wanted's and the cutover's locked re-reads
    litellm = MagicMock()
    litellm.get_model_info = AsyncMock(return_value=[])
    litellm.create_model = AsyncMock(return_value={"model_info": {"id": "m-1"}})
    k8s = MagicMock()
    k8s.read_deployment_status = AsyncMock(return_value=_observed(dep))
    k8s.read_service_cluster_ip = AsyncMock(return_value="10.0.0.9")
    return litellm, k8s


@pytest.mark.parametrize("live", [
    {"sync_status": "OutOfSync", "health_status": "Progressing"},
    {"sync_status": "Synced", "health_status": "Degraded"},
])
async def test_pending_deployment_follows_the_model_pods(
    monkeypatch, mock_db, db_rows, default_release_v11, live_status, live
):
    dep = _routed(db_rows, mock_db, default_release_v11, pending=True, status="Pending", litellm_wanted=True)
    live_status.return_value = live
    litellm, k8s = _reconcile_env(monkeypatch, mock_db, dep)
    await reconcile_deployments._reconcile_aggregated(mock_db, litellm, k8s, dep)
    assert dep.status == "Ready" and dep.status_message is None
    assert dep.litellm_model_id == "m-1"
    assert litellm.create_model.await_args.kwargs["api_base"] == registration(dep)["api_base"]
    assert dep.router_cutover_pending is True


async def test_pending_deployment_with_a_router_error_is_not_read(
    monkeypatch, mock_db, db_rows, default_release_v11, live_status
):
    dep = _routed(db_rows, mock_db, default_release_v11, pending=True, status="Ready", litellm_wanted=True)
    dep.router_apply_error = "ArgoCD apply failed"
    litellm, k8s = _reconcile_env(monkeypatch, mock_db, dep)
    await reconcile_deployments._reconcile_aggregated(mock_db, litellm, k8s, dep)
    live_status.assert_not_awaited()
    assert dep.status == "Ready" and dep.litellm_model_id == "m-1"
    assert dep.router_apply_error == "ArgoCD apply failed"


async def test_pass_cuts_over_then_the_router_gate_applies(
    monkeypatch, mock_db, db_rows, default_release_v11, live_status, k8s_mock
):
    dep = _routed(db_rows, mock_db, default_release_v11, pending=True, status="Ready", litellm_wanted=True)
    live_status.return_value = SYNCED
    litellm, k8s = _reconcile_env(monkeypatch, mock_db, dep)
    model_url = registration(dep)["api_base"]
    await reconcile_deployments._reconcile_aggregated(mock_db, litellm, k8s, dep)
    assert dep.router_cutover_pending is False and dep.status == "Ready"
    assert litellm.create_model.await_args.kwargs["api_base"] == model_url  # the router's URL is the same
    live_status.assert_awaited_once()  # the cutover's read; the router gate reads from the next pass


async def test_the_swap_is_the_last_step_of_a_pass(monkeypatch, mock_db, db_rows, default_release_v11, live_status):
    """A step that fails after the swap would roll back the pass's record of it: none runs after it."""
    dep = _routed(db_rows, mock_db, default_release_v11, pending=True, status="Ready")
    live_status.return_value = SYNCED
    litellm, k8s = _reconcile_env(monkeypatch, mock_db, dep)
    order = []
    monkeypatch.setattr(
        reconcile_deployments, "_sync_live_changes", AsyncMock(side_effect=lambda *a: order.append("sync"))
    )
    monkeypatch.setattr(
        reconcile_deployments, "_cutover_router", AsyncMock(side_effect=lambda *a: order.append("cutover"))
    )
    await reconcile_deployments._reconcile_aggregated(mock_db, litellm, k8s, dep)
    assert order == ["sync", "cutover"]
    assert reconcile_deployments._cutover_router.await_args.args == (mock_db, dep, "Ready", _observed(dep))


async def test_a_pass_during_the_relabelling_rollout_does_not_cut_over(
    monkeypatch, mock_db, db_rows, default_release_v11, live_status, k8s_mock
):
    dep = _routed(db_rows, mock_db, default_release_v11, pending=True, status="Updating")
    live_status.return_value = SYNCED
    litellm, k8s = _reconcile_env(monkeypatch, mock_db, dep)
    k8s.read_deployment_status.return_value = _observed(dep, updated=1, total=3)  # a surge rollout under way
    await reconcile_deployments._reconcile_aggregated(mock_db, litellm, k8s, dep)
    assert dep.status == "Updating" and dep.router_cutover_pending is True
    live_status.assert_not_awaited()
    k8s_mock.delete.assert_not_awaited()


async def test_cut_over_deployment_waits_for_its_router(
    monkeypatch, mock_db, db_rows, default_release_v11, live_status
):
    dep = _routed(db_rows, mock_db, default_release_v11, pending=False, status="Ready", litellm_wanted=True)
    live_status.return_value = {"sync_status": "OutOfSync", "health_status": "Progressing"}
    litellm, k8s = _reconcile_env(monkeypatch, mock_db, dep)
    await reconcile_deployments._reconcile_aggregated(mock_db, litellm, k8s, dep)
    assert dep.status == "Updating"
    litellm.create_model.assert_not_awaited()


async def test_cutover_reads_nothing_without_a_pending_cutover(db, routed_dep, k8s_mock, live_status):
    await _cutover(db, routed_dep)
    live_status.assert_not_awaited()
    k8s_mock.delete.assert_not_awaited()
    k8s_mock.create_or_patch.assert_not_awaited()


async def test_router_less_deployment_is_not_read(monkeypatch, mock_db, default_release_v11, live_status):
    dep = _legacy(mock_db, status="Ready", litellm_wanted=True)
    litellm, k8s = _reconcile_env(monkeypatch, mock_db, dep)
    await reconcile_deployments._reconcile_aggregated(mock_db, litellm, k8s, dep)
    live_status.assert_not_awaited()
    assert dep.litellm_model_id == "m-1"


# ─── ruling 5: the router keeps the deployment's URL ──────────────────────────


@pytest.mark.parametrize("path", ["/", "/llama", "/llama/"])
async def test_router_ingress_keeps_the_model_host_and_path(db_rows, mock_db, default_release_v11, live_status, path):
    dep = _routed(
        db_rows, mock_db, default_release_v11, pending=True, ingress_host="llama.example.com", ingress_path=path
    )
    stack = _stack_of(db_rows, dep)
    model_rule = build_ingress(dep)["spec"]["rules"][0]
    router_rule = llmd_stacks.ingress_for(stack)["spec"]["rules"][0]
    assert router_rule["host"] == model_rule["host"] == llmd_stacks.ingress_host(stack)
    assert router_rule["http"]["paths"][0]["path"] == model_rule["http"]["paths"][0]["path"]
    assert router_rule["http"]["paths"][0]["pathType"] == model_rule["http"]["paths"][0]["pathType"]
    dep.router_cutover_pending = False
    live_status.return_value = SYNCED
    base, reason = await reconcile_deployments._router_target(mock_db, dep)
    assert reason is None and base == ingress_api_base(dep)
    assert registration(dep, base)["api_base"] == registration(dep)["api_base"]


# ─── ruling 6: the cutover ────────────────────────────────────────────────────


async def test_cutover_deletes_the_model_ingress_before_creating_the_routers(
    db, db_rows, pending_dep, k8s_mock, live_status
):
    live_status.return_value = SYNCED
    model_ingress = build_ingress(pending_dep)["metadata"]["name"]
    await _cutover(db, pending_dep)
    calls = [c for c in k8s_mock.mock_calls if c[0] in ("delete", "create_or_patch")]
    assert [c[0] for c in calls] == ["delete", "create_or_patch"]
    assert calls[0].args[1] == {"ingress": model_ingress}
    stack = _stack_of(db_rows, pending_dep)
    assert calls[1].args[1] == [llmd_stacks.ingress_for(stack)]
    assert [e.event_type for e in _events(db)] == ["RouterCutover"]
    assert pending_dep.router_apply_error is None


async def test_cutover_failure_is_recorded_and_alerted(db, pending_dep, k8s_mock, live_status):
    live_status.return_value = SYNCED
    k8s_mock.create_or_patch.side_effect = [RuntimeError("admission denied"), None]
    with patch.object(reconcile_deployments, "_maybe_alert", AsyncMock()) as alert:
        await _cutover(db, pending_dep)
    events = _events(db)
    assert [e.event_type for e in events] == ["RouterCutoverFailed"] and events[0].severity == "error"
    assert "admission denied" in pending_dep.router_apply_error
    alert.assert_awaited_once()


async def test_cutover_locks_the_row_and_rechecks_it_before_the_swap(db, pending_dep, k8s_mock, live_status):
    live_status.return_value = SYNCED

    async def concurrent_retry_failed(row, *a, **kw):  # the locked re-read sees another writer's error
        row.router_apply_error = "ArgoCD apply failed"

    db.refresh = AsyncMock(side_effect=concurrent_retry_failed)
    await _cutover(db, pending_dep)
    assert db.refresh.await_args == call(pending_dep, with_for_update=True)  # the whole row, under the lock
    k8s_mock.delete.assert_not_awaited()
    k8s_mock.create_or_patch.assert_not_awaited()


async def test_cutover_swaps_with_the_row_and_stack_as_read_under_the_lock(
    db, db_rows, pending_dep, k8s_mock, live_status
):
    live_status.return_value = SYNCED
    current_ingress = build_ingress(pending_dep)["metadata"]["name"]
    pending_dep.legacy_names = True
    legacy_ingress = build_ingress(pending_dep)["metadata"]["name"]
    pending_dep.legacy_names = False
    assert legacy_ingress != current_ingress
    order = []
    db.flush = AsyncMock(side_effect=lambda *a: order.append("flush"))

    async def adopted_legacy_names(row, *a, **kw):  # a change another writer committed before the lock
        order.append("refresh")
        row.legacy_names = True

    db.refresh = AsyncMock(side_effect=adopted_legacy_names)
    await _cutover(db, pending_dep)
    assert order[:2] == ["flush", "refresh"]  # this pass's own changes are written before the re-read
    assert call(CustomLlmdStack, pending_dep.router_stack_id, populate_existing=True) in db.get.await_args_list
    k8s_mock.delete.assert_awaited_once_with(pending_dep.namespace, {"ingress": legacy_ingress})
    assert pending_dep.router_cutover_pending is False


@pytest.mark.parametrize("status, observed", [
    ("Ready", {"template_labels": {}}),
    ("Ready", {"template_labels": {LABEL_LLMD_MODEL: "another-model"}}),
    ("Updating", {"updated": 1, "total": 2}),
    ("Ready", {"updated": 2, "total": 3}),
    ("Ready", {"updated": 1, "total": 1}),
    ("Ready", {"observed_generation": 2}),
    ("Pending", {"ready": 0, "available": 0}),
], ids=[
    "pods-predate-the-label", "another-models-label", "rollout-in-progress", "an-old-pod-still-runs",
    "fewer-updated-than-desired", "spec-not-yet-observed", "pods-not-ready",
])
async def test_cutover_waits_until_the_router_reaches_every_model_pod(
    db, pending_dep, k8s_mock, live_status, status, observed
):
    live_status.return_value = SYNCED
    await _cutover(db, pending_dep, status, **observed)
    live_status.assert_not_awaited()  # the router is not read while the pods are not ready for it
    k8s_mock.delete.assert_not_awaited()
    k8s_mock.create_or_patch.assert_not_awaited()
    assert pending_dep.router_cutover_pending is True


async def test_cutover_swaps_once_every_pod_is_ready_rolled_out_and_labelled(db, pending_dep, k8s_mock, live_status):
    live_status.return_value = SYNCED
    await _cutover(db, pending_dep)
    k8s_mock.delete.assert_awaited_once()
    assert pending_dep.router_cutover_pending is False


async def test_a_failed_cutover_restores_the_model_ingress_with_its_live_owner(
    db, pending_dep, k8s_mock, live_status
):
    live_status.return_value = SYNCED
    k8s_mock.create_or_patch.side_effect = [RuntimeError("boom"), None]
    await _cutover(db, pending_dep, labels={LABEL_OWNER: LEGACY_OWNER})  # created before the owner rename
    restored = k8s_mock.create_or_patch.await_args_list[-1].args[1]
    assert restored == [build_ingress(pending_dep, LEGACY_OWNER)]
    assert restored[0]["metadata"]["labels"][LABEL_OWNER] == LEGACY_OWNER


async def test_cutover_waits_while_a_router_error_stands(db, pending_dep, k8s_mock, live_status):
    pending_dep.router_apply_error = "Router Ingress cutover failed: boom"
    live_status.return_value = SYNCED
    await _cutover(db, pending_dep)
    live_status.assert_not_awaited()
    k8s_mock.delete.assert_not_awaited()


async def test_retry_clears_a_cutover_error_without_the_router_ingress(admin_client, pending_dep, k8s_mock, argo_mock):
    pending_dep.router_apply_error = "Router Ingress cutover failed: boom"
    r = await admin_client.post(f"/api/model-deployments/{pending_dep.id}/router/retry")
    assert r.status_code == 200, r.text
    assert r.json()["router_apply_error"] is None and r.json()["router_cutover_pending"] is True
    argo_mock.apply_application.assert_awaited_once()
    k8s_mock.create_or_patch.assert_not_awaited()


async def test_retry_of_a_cut_over_router_still_applies_its_ingress(admin_client, db_rows, routed_dep, k8s_mock):
    r = await admin_client.post(f"/api/model-deployments/{routed_dep.id}/router/retry")
    assert r.status_code == 200, r.text
    assert _ingresses(k8s_mock) == [llmd_stacks.ingress_for(_stack_of(db_rows, routed_dep))]


# ─── ruling 7: delete ─────────────────────────────────────────────────────────


async def test_delete_during_cutover_removes_the_stack_and_both_ingresses(
    admin_client, db_rows, pending_dep, k8s_mock, argo_mock
):
    stack = _stack_of(db_rows, pending_dep)
    r = await admin_client.delete(f"/api/model-deployments/{pending_dep.id}")
    assert r.status_code == 200, r.text
    names = {n for call in k8s_mock.delete.await_args_list for n in call.args[1].values()}
    assert {build_ingress(pending_dep)["metadata"]["name"], llmd_ingress_name(stack)} <= names
    argo_mock.delete_application.assert_awaited_once_with("argocd", stack.argo_app_name)


async def test_delete_after_the_cutover_leaves_no_model_ingress_to_remove(admin_client, db_rows, routed_dep, k8s_mock):
    stack = _stack_of(db_rows, routed_dep)
    r = await admin_client.delete(f"/api/model-deployments/{routed_dep.id}")
    assert r.status_code == 200, r.text
    deleted = [call.args[1] for call in k8s_mock.delete.await_args_list]
    assert {"ingress": llmd_ingress_name(stack)} in deleted
    assert all(set(names) != {"deployment", "service", "ingress"} for names in deleted)


# ─── the button needs pods the router can select ──────────────────────────────


async def test_convert_reads_the_live_pod_template_and_never_rolls_the_pods(admin_client, legacy_dep, k8s_mock):
    r = await _convert(admin_client, legacy_dep)
    assert r.status_code == 200, r.text
    k8s_mock.read_deployment.assert_awaited_once_with(
        legacy_dep.namespace, k8s_resource_names(legacy_dep)["deployment"]
    )
    k8s_mock.create_or_patch.assert_not_awaited()


@pytest.mark.parametrize("template_labels", [{}, {LABEL_LLMD_MODEL: "another-model"}], ids=["none", "another"])
async def test_convert_refuses_pods_without_the_routers_label(
    admin_client, legacy_dep, k8s_mock, argo_mock, template_labels
):
    k8s_mock.read_deployment.return_value = {"labels": {}, "template_labels": template_labels}
    r = await _convert(admin_client, legacy_dep)
    assert r.status_code == 400 and r.json()["detail"] == PODS_PREDATE_LLMD_LABELS
    argo_mock.apply_application.assert_not_awaited()
    k8s_mock.create_or_patch.assert_not_awaited()
    assert legacy_dep.llmd_release_id is None and legacy_dep.router_cutover_pending is False


async def test_convert_refuses_a_deployment_missing_from_the_cluster(admin_client, legacy_dep, k8s_mock, argo_mock):
    k8s_mock.read_deployment.return_value = None
    r = await _convert(admin_client, legacy_dep)
    assert r.status_code == 400
    argo_mock.apply_application.assert_not_awaited()


async def test_edit_save_converts_and_relabels_pods_that_predate_the_label(admin_client, legacy_dep, k8s_mock):
    k8s_mock.read_deployment.return_value = {"labels": {}, "template_labels": {}}
    r = await admin_client.put(f"/api/model-deployments/{legacy_dep.id}", json={"replicas": 2})
    assert r.status_code == 200, r.text
    assert legacy_dep.router_cutover_pending is True
    applied = k8s_mock.create_or_patch.await_args_list[0].args[1]
    deployment = next(o for o in applied if o["kind"] == "Deployment")
    assert deployment["spec"]["template"]["metadata"]["labels"][LABEL_LLMD_MODEL] == model_label("llama")


# ─── an edit or re-apply that names no release is saved even when the conversion is refused ───


async def test_edit_save_with_a_router_the_default_release_cannot_run_is_saved_without_converting(
    admin_client, db_rows, mock_db, default_release_v11, k8s_mock, argo_mock
):
    dep = _legacy(mock_db, recipe_id=_router_recipe(db_rows, V09_ONLY).id)
    r = await admin_client.put(f"/api/model-deployments/{dep.id}", json={"replicas": 3})
    assert r.status_code == 200, r.text
    body = r.json()
    assert [w for w in body["warnings"] if w.startswith(NOT_CONVERTED) and "router-v0.9" in w]
    assert body["router_cutover_pending"] is False and body["llmd_release_id"] is None
    assert dep.replicas == 3
    k8s_mock.create_or_patch.assert_awaited_once()  # the edit itself is applied
    argo_mock.apply_application.assert_not_awaited()


async def test_reapply_whose_conversion_is_refused_is_saved_without_converting(
    admin_client, db_rows, legacy_dep, k8s_mock, argo_mock
):
    recipe = _router_recipe(db_rows, V09_ONLY)
    r = await admin_client.post(f"/api/model-deployments/{legacy_dep.id}/reapply", json={"recipe_id": str(recipe.id)})
    assert r.status_code == 200, r.text
    assert [w for w in r.json()["warnings"] if w.startswith(NOT_CONVERTED) and "router-v0.9" in w]
    assert legacy_dep.router_cutover_pending is False and legacy_dep.llmd_release_id is None
    k8s_mock.create_or_patch.assert_awaited_once()
    argo_mock.apply_application.assert_not_awaited()


async def test_reapply_whose_serving_changes_do_not_fit_is_saved_without_them(
    admin_client, db_rows, legacy_dep, k8s_mock, argo_mock
):
    recipe = _register(db_rows, _recipe(
        id=uuid.uuid4(), router=PRECISE, runtime=None, vllm_extra_args=["--block-size", "16"],
    ))  # fmt: skip
    r = await admin_client.post(f"/api/model-deployments/{legacy_dep.id}/reapply", json={"recipe_id": str(recipe.id)})
    assert r.status_code == 200, r.text
    assert [w for w in r.json()["warnings"] if w.startswith(NOT_CONVERTED) and "--block-size" in w]
    assert legacy_dep.router_cutover_pending is False and legacy_dep.llmd_release_id is None
    assert "enable-scale-out" not in (legacy_dep.engine_args or {}) and not (legacy_dep.runtime or {}).get("kv_events")
    k8s_mock.create_or_patch.assert_awaited_once()
    argo_mock.apply_application.assert_not_awaited()


async def test_edit_save_naming_an_archived_release_is_refused(admin_client, db_rows, legacy_dep, k8s_mock):
    archived = _register(db_rows, _release(name="old", archived=True))
    r = await admin_client.put(
        f"/api/model-deployments/{legacy_dep.id}", json={"replicas": 2, "llmd_release_id": str(archived.id)}
    )
    assert r.status_code == 400 and "archived" in r.text
    k8s_mock.create_or_patch.assert_not_awaited()
    assert legacy_dep.llmd_release_id is None


# ─── the router stack is reserved before the pods roll ────────────────────────


def _name_taken(mock_db):
    """Another stack already holds the router's Argo CD Application name."""
    mock_db.scalar = AsyncMock(return_value=uuid.uuid4())


async def test_edit_save_whose_router_name_is_taken_is_saved_without_converting(
    admin_client, mock_db, legacy_dep, k8s_mock, argo_mock
):
    _name_taken(mock_db)
    r = await admin_client.put(f"/api/model-deployments/{legacy_dep.id}", json={"replicas": 2})
    assert r.status_code == 200, r.text
    assert [w for w in r.json()["warnings"] if w.startswith(NOT_CONVERTED) and "already exists" in w]
    assert legacy_dep.router_cutover_pending is False and legacy_dep.router_stack_id is None
    k8s_mock.create_or_patch.assert_awaited_once()
    argo_mock.apply_application.assert_not_awaited()
    assert not [a for a in mock_db.add.call_args_list if isinstance(a.args[0], CustomLlmdStack)]


async def test_edit_save_naming_a_release_whose_router_name_is_taken_is_refused_before_the_rollout(
    admin_client, mock_db, legacy_dep, release_v10, k8s_mock
):
    _name_taken(mock_db)
    r = await admin_client.put(
        f"/api/model-deployments/{legacy_dep.id}", json={"replicas": 2, "llmd_release_id": str(release_v10.id)}
    )
    assert r.status_code == 409 and "already exists" in r.text
    k8s_mock.create_or_patch.assert_not_awaited()


async def test_convert_refuses_a_router_name_another_stack_holds(
    admin_client, mock_db, legacy_dep, k8s_mock, argo_mock
):
    _name_taken(mock_db)
    r = await _convert(admin_client, legacy_dep)
    assert r.status_code == 409 and "already exists" in r.text
    argo_mock.apply_application.assert_not_awaited()
    assert legacy_dep.llmd_release_id is None and legacy_dep.router_cutover_pending is False


async def test_a_recorded_stack_the_deployment_does_not_own_stops_the_conversion_only(
    admin_client, db_rows, mock_db, default_release_v11, k8s_mock, argo_mock
):
    shared = CustomLlmdStack(id=uuid.uuid4(), name="shared-router")
    db_rows[(CustomLlmdStack, shared.id)] = shared
    recipe = _router_recipe(db_rows, NO_HIT_LRU)
    dep = _legacy(mock_db, recipe_id=recipe.id, router_stack_id=shared.id, router_stack_created=False)
    assert (await _convert(admin_client, dep)).status_code == 409
    r = await admin_client.put(f"/api/model-deployments/{dep.id}", json={"replicas": 2})
    assert r.status_code == 200, r.text
    assert [w for w in r.json()["warnings"] if w.startswith(NOT_CONVERTED) and "does not own" in w]
    assert dep.llmd_release_id is None and dep.router_stack_id == shared.id
    k8s_mock.create_or_patch.assert_awaited_once()
    argo_mock.apply_application.assert_not_awaited()


# ─── who converts: an admin's save, re-apply or button; never a team operator ───


async def test_team_operator_reapply_does_not_convert(super_user, db_rows, mock_db, legacy_dep, k8s_mock, argo_mock):
    recipe = _router_recipe(db_rows, NO_HIT_LRU)
    body = serving_access.OperatorReapply(recipe_id=recipe.id)
    with patch("app.api.model_deployments._plan_conversion", AsyncMock()) as plan:
        out = await serving_access.team_reapply(body, dep=legacy_dep, user=super_user, db=mock_db, litellm=MagicMock())
    assert out == {"id": legacy_dep.id, "warnings": []}
    plan.assert_not_awaited()  # not even planned: no warning either
    assert legacy_dep.llmd_release_id is None and legacy_dep.router_cutover_pending is False
    assert legacy_dep.router == recipe.router  # the recipe's router is stored, as before
    k8s_mock.create_or_patch.assert_awaited_once()
    argo_mock.apply_application.assert_not_awaited()
    assert [e.event_type for e in _events(mock_db)] == ["RecipeApplied"]


async def test_admin_mcp_reapply_converts(super_user, mock_db, legacy_dep, monkeypatch):
    diff = {"rollout": {"blocked": None}, "manifests": [{"kind": "values.yaml", "changed": 1}]}
    monkeypatch.setattr(mcp_serving.deployments, "deployment_recipe_diff", AsyncMock(return_value=diff))
    apply = AsyncMock(return_value={"id": str(legacy_dep.id)})
    monkeypatch.setattr(mcp_serving.deployments, "apply_deployment_recipe", apply)
    preview = await mcp_serving.recovery_recipe(str(legacy_dep.id), {}, super_user, mock_db)
    await mcp_serving.recovery_recipe(str(legacy_dep.id), {}, super_user, mock_db, preview_id=preview["preview_id"])
    assert apply.await_args.kwargs == {"convert": True}


# ─── image tag keys ───────────────────────────────────────────────────────────


async def test_convert_refuses_an_unknown_image_tag_key(admin_client, legacy_dep, argo_mock):
    r = await _convert(admin_client, legacy_dep, {"llmd_image_tags": {"epp": "v1", "router": "v2"}})
    assert r.status_code == 400 and "router" in r.json()["detail"]
    argo_mock.apply_application.assert_not_awaited()


@pytest.mark.parametrize("fixture", ["legacy_dep", "routed_dep"])
async def test_edit_save_refuses_an_unknown_image_tag_key(admin_client, k8s_mock, request, fixture):
    dep = request.getfixturevalue(fixture)
    r = await admin_client.put(f"/api/model-deployments/{dep.id}", json={"llmd_image_tags": {"proxy": "v1"}})
    assert r.status_code == 400 and "proxy" in r.json()["detail"]
    k8s_mock.create_or_patch.assert_not_awaited()

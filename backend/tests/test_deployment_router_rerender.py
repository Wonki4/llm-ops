"""Editing a deployment, or re-applying its recipe, re-renders the router stack only when the
release, the image tags or the router features change. A plain edit patches only modelServers."""

# ruff: noqa: F811
import copy
import uuid
from unittest.mock import AsyncMock

import pytest

from app.api.model_deployments import _router_needs_rerender
from app.db.models.custom_llmd_stack import CustomLlmdStack
from app.services import aggregated_router, llmd_features, llmd_releases, pd_router
from tests.test_aggregated_router import _routed
from tests.test_deploy_llmd_release import (  # noqa: F401  (fixtures)
    _applied_sidecar,
    _register,
    _release,
    _router_recipe,
    archived_release,
    k8s_mock,
    release_v09,
    release_v11,
)
from tests.test_deployment_reapply import _row
from tests.test_storage_recipes_deployments import _result


@pytest.fixture(autouse=True)
def _live_deployment(k8s_mock):
    k8s_mock.read_deployment = AsyncMock(return_value={"labels": {}})


@pytest.fixture
def release_v10(db_rows):
    return _register(db_rows, _release(
        name="v1.0.0", chart_version="v1.0.0", epp_tag="v1.0.0", envoy_tag="distroless-v1.33.2",
        sidecar_tag="v1.0.0",
    ))


@pytest.fixture
def stack_of(db_rows):
    return lambda dep: db_rows[(CustomLlmdStack, dep.router_stack_id)]


def _with_stack(db_rows, mock_db, dep, release):
    """Give ``dep`` the router stack it would have been created with."""
    stack = aggregated_router.stack_for(dep, release)
    stack.id = uuid.uuid4()
    db_rows[(CustomLlmdStack, stack.id)] = stack
    dep.router_stack_id, dep.router_stack_created = stack.id, True
    mock_db.execute = AsyncMock(return_value=_result(dep))
    return dep


@pytest.fixture
def routed_dep(db_rows, mock_db, release_v11):
    return _with_stack(db_rows, mock_db, _routed(release_v11), release_v11)


@pytest.fixture
def dep_on_archived_release(db_rows, mock_db, archived_release):
    return _with_stack(db_rows, mock_db, _routed(archived_release), archived_release)


@pytest.fixture
def recipe_now_no_hit_lru(db_rows):
    return _router_recipe(db_rows, {"features": {"load_balance": {}, "prefix_cache": {"no_hit_lru": True}}})


def _put(client, dep, body):
    return client.put(f"/api/model-deployments/{dep.id}", json=body)


def _epp_tag(stack) -> str:
    return stack.values_snapshot["router"]["epp"]["image"]["tag"]


# ─── the brief ────────────────────────────────────────────────────────────────


async def test_plain_edit_keeps_stack_values(admin_client, routed_dep, stack_of):
    before = copy.deepcopy(stack_of(routed_dep).values_snapshot)
    r = await _put(admin_client, routed_dep, {"replicas": 2})
    assert r.status_code == 200, r.text
    after = stack_of(routed_dep).values_snapshot
    assert {k: v for k, v in after["router"].items() if k != "modelServers"} == \
           {k: v for k, v in before["router"].items() if k != "modelServers"}


async def test_tag_change_rerenders(admin_client, routed_dep, stack_of):
    r = await _put(admin_client, routed_dep, {"llmd_image_tags": {"epp": "v1.1.1"}})
    assert r.status_code == 200, r.text
    assert _epp_tag(stack_of(routed_dep)) == "v1.1.1"
    assert stack_of(routed_dep).epp_tag == "v1.1.1"
    assert r.json()["llmd_image_tags"] == {"epp": "v1.1.1", "envoy": "distroless-v1.40.2"}


async def test_release_change_rerenders_chart(admin_client, routed_dep, release_v10, stack_of):
    r = await _put(admin_client, routed_dep, {"llmd_release_id": str(release_v10.id)})
    assert r.status_code == 200, r.text
    stack = stack_of(routed_dep)
    assert stack.chart_version == "v1.0.0" and stack.llmd_release_id == release_v10.id
    assert _epp_tag(stack) == "v1.0.0"


async def test_edit_on_archived_release_still_works(admin_client, dep_on_archived_release, stack_of):
    before = copy.deepcopy(stack_of(dep_on_archived_release).values_snapshot)
    r = await _put(admin_client, dep_on_archived_release, {"replicas": 3})
    assert r.status_code == 200, r.text
    assert stack_of(dep_on_archived_release).chart_version == "v1.1.0"
    assert stack_of(dep_on_archived_release).values_snapshot["router"]["epp"] == before["router"]["epp"]


async def test_switch_to_archived_release_rejected(admin_client, routed_dep, archived_release, k8s_mock):
    r = await _put(admin_client, routed_dep, {"llmd_release_id": str(archived_release.id)})
    assert r.status_code == 400
    k8s_mock.create_or_patch.assert_not_awaited()


async def test_reapply_with_new_features_rerenders(admin_client, routed_dep, recipe_now_no_hit_lru, stack_of):
    r = await admin_client.post(
        f"/api/model-deployments/{routed_dep.id}/reapply", json={"recipe_id": str(recipe_now_no_hit_lru.id)}
    )
    assert r.status_code == 200, r.text
    config = stack_of(routed_dep).values_snapshot["router"]["epp"]["pluginsCustomConfig"]["epp-config.yaml"]
    assert "no-hit-lru-scorer" in config
    assert routed_dep.router["features"]["prefix_cache"]["no_hit_lru"] is True


# ─── how the request merges ───────────────────────────────────────────────────


@pytest.mark.parametrize("updates,expected", [
    ({"replicas": 2}, False),
    ({"llmd_release_id": "same"}, False),
    ({"llmd_release_id": "other"}, True),
    ({"llmd_image_tags": {"epp": "v1"}}, False),
    ({"llmd_image_tags": {"epp": "v2"}}, True),
    ({"router": {"features": {"load_balance": {}}}}, False),
    ({"router": {"features": {"prefix_cache": {}}}}, True),
])
def test_router_needs_rerender(updates, expected):
    dep = _row(
        llmd_release_id="same", llmd_image_tags={"epp": "v1"}, router={"features": {"load_balance": {}}},
    )
    assert _router_needs_rerender(dep, updates) is expected


async def test_tags_merge_over_the_stored_ones(admin_client, db_rows, mock_db, release_v11):
    dep = _routed(release_v11, tags={"epp": "mirror", "envoy": "mirror-envoy"})
    _with_stack(db_rows, mock_db, dep, release_v11)
    r = await _put(admin_client, dep, {"llmd_image_tags": {"epp": "other"}})
    assert r.status_code == 200, r.text
    assert dep.llmd_image_tags == {"epp": "other", "envoy": "mirror-envoy"}


async def test_blank_tag_falls_back_to_the_release(admin_client, db_rows, mock_db, release_v11):
    dep = _routed(release_v11, tags={"epp": "mirror"})
    _with_stack(db_rows, mock_db, dep, release_v11)
    r = await _put(admin_client, dep, {"llmd_image_tags": {"epp": " "}})
    assert r.status_code == 200, r.text
    assert dep.llmd_image_tags["epp"] == "v1.1.0"


async def test_release_change_drops_the_stored_overrides(admin_client, db_rows, mock_db, release_v11, release_v10):
    dep = _routed(release_v11, tags={"epp": "mirror", "envoy": "mirror-envoy"})
    _with_stack(db_rows, mock_db, dep, release_v11)
    r = await _put(admin_client, dep, {"llmd_release_id": str(release_v10.id), "llmd_image_tags": {"envoy": "e2"}})
    assert r.status_code == 200, r.text
    assert dep.llmd_release_id == release_v10.id
    assert dep.llmd_image_tags == {"epp": "v1.0.0", "envoy": "e2"}


async def test_sidecar_tag_on_aggregated_update_rejected(admin_client, routed_dep, k8s_mock):
    r = await _put(admin_client, routed_dep, {"llmd_image_tags": {"sidecar": "x"}})
    assert r.status_code == 400
    k8s_mock.create_or_patch.assert_not_awaited()


async def test_update_has_no_router_field(admin_client, routed_dep, stack_of):
    before = copy.deepcopy(routed_dep.router)
    r = await _put(admin_client, routed_dep, {"router": {"features": {"load_balance": {}}}})
    assert r.status_code == 200, r.text  # unknown keys are ignored: the router changes through the recipe only
    assert routed_dep.router == before


async def test_release_change_checks_the_router_against_the_new_release(
    admin_client, db_rows, mock_db, release_v11, release_v09, k8s_mock
):
    router = llmd_features.normalize_router(
        {"features": {"prefix_cache": {}, "precise_prefix_cache": {"block_size": 64}}},
        mode="aggregated", engine="vllm", feature_set="router-v1",
    )
    dep = _routed(release_v11, router=router)
    _with_stack(db_rows, mock_db, dep, release_v11)
    r = await _put(admin_client, dep, {"llmd_release_id": str(release_v09.id)})
    assert r.status_code == 400
    k8s_mock.create_or_patch.assert_not_awaited()


async def test_reapply_checks_the_recipe_router_against_the_current_release(
    admin_client, db_rows, mock_db, release_v09, k8s_mock
):
    dep = _routed(release_v09)
    _with_stack(db_rows, mock_db, dep, release_v09)
    recipe = _router_recipe(db_rows, {"features": {"prefix_cache": {}, "precise_prefix_cache": {"block_size": 64}}})
    r = await admin_client.post(f"/api/model-deployments/{dep.id}/reapply", json={"recipe_id": str(recipe.id)})
    assert r.status_code == 400
    k8s_mock.create_or_patch.assert_not_awaited()


# ─── applying the stack ───────────────────────────────────────────────────────


async def test_plain_edit_applies_the_stack_with_its_ingress(admin_client, routed_dep, k8s_mock):
    await _put(admin_client, routed_dep, {"replicas": 2})
    assert k8s_mock.apply_stack.await_args.kwargs.get("ingress", True) is True


@pytest.mark.parametrize("pending,ingress", [(False, True), (True, False)])
async def test_rerender_leaves_the_router_ingress_out_while_cutting_over(
    admin_client, routed_dep, k8s_mock, pending, ingress
):
    routed_dep.router_cutover_pending = pending
    r = await _put(admin_client, routed_dep, {"llmd_image_tags": {"epp": "v1.1.1"}})
    assert r.status_code == 200, r.text
    assert k8s_mock.apply_stack.await_args.kwargs["ingress"] is ingress


async def test_unrenderable_router_fails_before_the_rollout(admin_client, routed_dep, monkeypatch, k8s_mock):
    monkeypatch.setattr(aggregated_router, "stack_for", lambda *a, **kw: (_ for _ in ()).throw(ValueError("boom")))
    r = await _put(admin_client, routed_dep, {"llmd_image_tags": {"epp": "v1.1.1"}})
    assert r.status_code == 400 and "boom" in r.text
    k8s_mock.create_or_patch.assert_not_awaited()


# ─── prefill/decode ───────────────────────────────────────────────────────────


@pytest.fixture
async def pd_dep(db_rows, mock_db, release_v11):
    router = llmd_features.default_router("pd", release_v11.feature_set)
    dep = _row(
        model_name="glm", serving_mode="pd", pd_config={"prefill": {"replicas": 1}, "decode": {"replicas": 1}},
        router=router, llmd_release_id=release_v11.id,
        llmd_image_tags=llmd_releases.image_tags(release_v11, None, pd=True),
    )
    values, release = await pd_router.stack_values(mock_db, dep)
    epp = llmd_releases.images(release, dep.llmd_image_tags)["epp"]
    stack = CustomLlmdStack(
        id=uuid.uuid4(), name=pd_router.stack_name(dep), target_model_name=dep.model_name, namespace=dep.namespace,
        argo_app_name="x", helm_values=values, values_snapshot=copy.deepcopy(values), llmd_release_id=release.id,
        chart_repo=release.chart_repo, chart_name=release.chart_name, chart_version=release.chart_version,
        epp_registry=epp["registry"], epp_repository=epp["repository"], epp_tag=epp["tag"],
    )
    db_rows[(CustomLlmdStack, stack.id)] = stack
    dep.router_stack_id, dep.router_stack_created = stack.id, True
    mock_db.execute = AsyncMock(return_value=_result(dep))
    return dep


async def test_sidecar_tag_change_reapplies_the_decode_manifest(
    admin_client, pd_dep, k8s_mock, stack_of, mock_db
):
    r = await _put(admin_client, pd_dep, {"llmd_image_tags": {"sidecar": "v1.1.9"}})
    assert r.status_code == 200, r.text
    assert _applied_sidecar(k8s_mock)["image"].endswith(":v1.1.9")
    assert pd_dep.llmd_image_tags["sidecar"] == "v1.1.9"
    k8s_mock.apply_stack.assert_awaited_once()
    assert stack_of(pd_dep).values_snapshot == (await pd_router.stack_values(mock_db, pd_dep))[0]


async def test_pd_release_change_moves_the_sidecar_and_the_stack(
    admin_client, pd_dep, release_v09, k8s_mock, stack_of
):
    router = llmd_features.default_router("pd", release_v09.feature_set)
    pd_dep.router = router  # a recipe of the old release's feature set would not fit the new one
    r = await _put(admin_client, pd_dep, {"llmd_release_id": str(release_v09.id)})
    assert r.status_code == 200, r.text
    sidecar = _applied_sidecar(k8s_mock)
    assert sidecar["image"].endswith(":v0.9.0")
    assert sidecar["args"] == list(release_v09.sidecar_args)
    stack = stack_of(pd_dep)
    assert stack.chart_version == "v0.9.0" and stack.llmd_release_id == release_v09.id
    config = stack.values_snapshot["router"]["epp"]["pluginsCustomConfig"]["pd-config.yaml"]
    assert config.startswith("apiVersion: llm-d.ai/v1alpha1\n")


async def test_pd_release_change_is_refused_on_a_stack_the_deployment_does_not_own(
    admin_client, pd_dep, release_v09, k8s_mock, stack_of
):
    pd_dep.router_stack_created = False  # it linked a shared stack
    r = await _put(admin_client, pd_dep, {"llmd_release_id": str(release_v09.id)})
    assert r.status_code == 409, r.text
    assert "does not own" in r.json()["detail"]
    k8s_mock.apply_stack.assert_not_awaited()


async def test_plain_pd_edit_leaves_the_stack_alone(admin_client, pd_dep, k8s_mock, stack_of):
    before = copy.deepcopy(stack_of(pd_dep).values_snapshot)
    r = await _put(admin_client, pd_dep, {"engine_args": {"max-num-seqs": 8}})
    assert r.status_code == 200, r.text
    assert stack_of(pd_dep).values_snapshot == before
    k8s_mock.apply_stack.assert_not_awaited()


# ─── recipe-diff and retry ────────────────────────────────────────────────────


def _age(stack, tag="old-epp"):
    for values in (stack.helm_values, stack.values_snapshot):
        values["router"]["epp"]["image"]["tag"] = tag


async def test_recipe_diff_current_side_is_the_deployed_stack(admin_client, routed_dep, stack_of, db_rows):
    _age(stack_of(routed_dep))
    recipe = _router_recipe(db_rows, {"features": {"load_balance": {}, "prefix_cache": {"no_hit_lru": True}}})
    r = await admin_client.get(f"/api/model-deployments/{routed_dep.id}/recipe-diff?recipe_id={recipe.id}")
    assert r.status_code == 200, r.text
    values_diff = next(m for m in r.json()["manifests"] if m["kind"] == "values.yaml")
    text = str(values_diff)
    assert "old-epp" in text  # what is deployed, not a fresh render of the release
    assert "no-hit-lru-scorer" in text  # what the recipe would render
    assert "v1.1.0" in text


async def test_recipe_diff_without_a_stack_renders_the_current_side_fresh(admin_client, db_rows, mock_db, release_v11):
    dep = _routed(release_v11)
    mock_db.execute = AsyncMock(return_value=_result(dep))
    recipe = _router_recipe(db_rows, {"features": {"load_balance": {}, "prefix_cache": {"no_hit_lru": True}}})
    r = await admin_client.get(f"/api/model-deployments/{dep.id}/recipe-diff?recipe_id={recipe.id}")
    assert r.status_code == 200, r.text
    assert r.json()["rollout"]["blocked"] is None
    assert "no-hit-lru-scorer" in str(next(m for m in r.json()["manifests"] if m["kind"] == "values.yaml"))


async def test_retry_reapplies_the_stored_stack_without_rerendering(admin_client, routed_dep, stack_of, k8s_mock):
    _age(stack_of(routed_dep))
    r = await admin_client.post(f"/api/model-deployments/{routed_dep.id}/router/retry")
    assert r.status_code == 200, r.text
    assert _epp_tag(stack_of(routed_dep)) == "old-epp"
    k8s_mock.apply_stack.assert_awaited_once()


async def test_retry_on_an_archived_release_works(admin_client, dep_on_archived_release, k8s_mock):
    r = await admin_client.post(f"/api/model-deployments/{dep_on_archived_release.id}/router/retry")
    assert r.status_code == 200, r.text
    k8s_mock.apply_stack.assert_awaited_once()


async def test_retry_renders_a_missing_stack(admin_client, db_rows, mock_db, release_v11, k8s_mock):
    dep = _routed(release_v11)
    mock_db.execute = AsyncMock(return_value=_result(dep))
    r = await admin_client.post(f"/api/model-deployments/{dep.id}/router/retry")
    assert r.status_code == 200, r.text
    assert dep.router_stack_id is not None
    k8s_mock.apply_stack.assert_awaited_once()

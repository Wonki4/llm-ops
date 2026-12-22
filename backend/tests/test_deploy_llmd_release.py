"""Every aggregated deployment gets an llm-d router from a chosen release; P/D sidecars come from the release."""

import types
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.db.models.custom_llmd_release import CustomLlmdRelease
from app.db.models.custom_llmd_stack import CustomLlmdStack
from app.services import aggregated_router, llmd_features, llmd_releases, llmd_stacks, pd_serving
from app.services.model_deployment_manifests import build_all
from tests.test_deployment_reapply import _recipe, _row
from tests.test_storage_recipes_deployments import _phases, _refresh, _resolved, _result

APPLY_STACK = llmd_stacks.apply_stack  # the real one: the autouse k8s_mock replaces the module attribute

DEPLOY = {
    "model_name": "llama", "namespace": "prod", "model_path": "/models/llama", "ingress_host": "llama.local",
    "storages": [],
}
PD_DEPLOY = {
    **DEPLOY, "model_name": "glm", "serving_mode": "pd",
    "pd_config": {"prefill": {"replicas": 1}, "decode": {"replicas": 1}},
}
ENV_SIDECAR_ARGS = ["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=1", "--secure-proxy=false"]


def _release(**kw) -> CustomLlmdRelease:
    base = dict(
        id=uuid.uuid4(), name="llm-d", chart_repo="oci://ghcr.io/llm-d/charts", chart_name="llm-d-router-standalone",
        chart_version="v1.1.0", feature_set="router-v1", epp_registry="ghcr.io",
        epp_repository="llm-d/llm-d-router-endpoint-picker", epp_tag="v1.1.0",
        envoy_repository="docker.io/envoyproxy/envoy", envoy_tag="distroless-v1.40.2",
        sidecar_repository="ghcr.io/llm-d/llm-d-router-disagg-sidecar", sidecar_tag="v1.1.0",
        sidecar_args=["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=1", "--secure-serving=false"],
        is_default=False, archived=False,
    )
    base.update(kw)
    return CustomLlmdRelease(**base)


@pytest.fixture(autouse=True)
def k8s_mock(mock_db, db_rows):
    """The Kubernetes client a deploy writes to. Router stacks are rendered but never sent to Argo CD."""
    mock_db.execute = AsyncMock(return_value=_result(None))
    mock_db.refresh = AsyncMock(side_effect=_refresh)
    mock_db.scalar = AsyncMock(return_value=None)
    k8s = MagicMock()
    k8s.create_or_patch = AsyncMock()
    with (
        patch("app.api.model_deployments.k8s_for_cluster", AsyncMock(return_value=k8s)),
        patch("app.api.model_deployments.resolve_entries", AsyncMock(side_effect=_resolved)),
        _phases({}),
        patch("app.api.model_deployments.resolve_gpu_type", AsyncMock(return_value=(None, None))),
        patch.object(llmd_stacks, "apply_stack", AsyncMock()) as apply_stack,
    ):
        k8s.apply_stack = apply_stack
        yield k8s


def _register(db_rows, row):
    db_rows[(type(row), row.id)] = row
    return row


@pytest.fixture
def release_v11(db_rows):
    """llm-d v1.1.0 with its router-v1 sidecar args (``--secure-serving=false``)."""
    return _register(db_rows, _release(name="v1.1.0"))


@pytest.fixture
def release_v09(db_rows):
    return _register(db_rows, _release(
        name="v0.9.0", chart_version="v0.9.0", feature_set="router-v0.9", epp_tag="v0.9.0",
        envoy_tag="distroless-v1.33.2", sidecar_tag="v0.9.0", sidecar_args=list(ENV_SIDECAR_ARGS),
    ))


@pytest.fixture
def env_release_v09(db_rows):
    """The release migration 073 seeds from the APP_LLMD_* settings."""
    return _register(db_rows, _release(
        name="env-v0.9.0", chart_version="v0.9.0", feature_set="router-v0.9", epp_tag="v0.9.0",
        envoy_tag="distroless-v1.33.2", sidecar_tag="main", sidecar_args=list(ENV_SIDECAR_ARGS),
    ))


@pytest.fixture
def archived_release(db_rows):
    return _register(db_rows, _release(name="old", archived=True))


def _router_recipe(db_rows, router):
    return _register(db_rows, _recipe(id=uuid.uuid4(), router=router, runtime=None))


@pytest.fixture
def recipe_with_no_hit_lru(db_rows):
    return _router_recipe(db_rows, {"features": {"load_balance": {}, "prefix_cache": {"no_hit_lru": True}}})


@pytest.fixture
def precise_recipe(db_rows):
    return _router_recipe(
        db_rows, {"features": {"prefix_cache": {}, "precise_prefix_cache": {"block_size": 64}}},
    )


@pytest.fixture
def advanced_v1_recipe(db_rows):
    config = "apiVersion: llm-d.ai/v1\nkind: EndpointPickerConfig\nplugins: []\n"
    return _router_recipe(db_rows, {
        "features": {"load_balance": {}, "prefix_cache": {}},
        "advanced": {"feature_set": "router-v1", "epp_config": config},
    })


# ─── the brief ────────────────────────────────────────────────────────────────


async def test_aggregated_deploy_always_gets_router(admin_client, default_release_v11, k8s_mock):
    r = await admin_client.post("/api/model-deployments", json={**DEPLOY, "recipe_id": None})
    assert r.status_code == 201
    dep = r.json()
    assert dep["llmd_release_id"] == str(default_release_v11.id)
    assert dep["llmd_image_tags"] == {"epp": "v1.1.0", "envoy": "distroless-v1.40.2"}
    assert dep["router"]["features"].keys() == {"load_balance", "prefix_cache"}
    applied = k8s_mock.create_or_patch.await_args.args[1]
    assert not any(o["kind"] == "Ingress" for o in applied)


async def test_recipe_router_wins_over_body(admin_client, default_release_v11, recipe_with_no_hit_lru):
    r = await admin_client.post("/api/model-deployments", json={**DEPLOY, "recipe_id": str(recipe_with_no_hit_lru.id),
                                                                "router": {"features": {"load_balance": {}}}})
    assert r.json()["router"]["features"]["prefix_cache"]["no_hit_lru"] is True


@pytest.mark.parametrize("release_fixture,status", [("archived_release", 400), ("release_v09", 400)])
async def test_incompatible_release_rejected(admin_client, request, release_fixture, status, precise_recipe):
    rel = request.getfixturevalue(release_fixture)
    r = await admin_client.post("/api/model-deployments", json={**DEPLOY, "recipe_id": str(precise_recipe.id),
                                                                "llmd_release_id": str(rel.id)})
    assert r.status_code == status


async def test_advanced_feature_set_mismatch_rejected(admin_client, release_v09, advanced_v1_recipe):
    r = await admin_client.post("/api/model-deployments", json={**DEPLOY, "recipe_id": str(advanced_v1_recipe.id),
                                                                "llmd_release_id": str(release_v09.id)})
    assert r.status_code == 400 and "router-v1" in r.text


def _applied_sidecar(k8s_mock) -> dict:
    # The brief picks the decode Deployment by a "decode" name suffix; pools are named "-dep-dc" now.
    decode = next(o for o in k8s_mock.create_or_patch.await_args.args[1]
                  if o["kind"] == "Deployment" and o["metadata"]["labels"][pd_serving.LABEL_PD_ROLE] == "decode")
    return next(c for c in decode["spec"]["template"]["spec"]["initContainers"] if c["name"] == "routing-proxy")


async def test_pd_sidecar_from_release(admin_client, db_rows, k8s_mock):
    """The image and args are the release's: its args differ from the portal's own SIDECAR_ARGS."""
    args = ["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=4", "--secure-proxy=false"]
    release = _register(db_rows, _release(
        name="v0.9-tuned", chart_version="v0.9.0", feature_set="router-v0.9", epp_tag="v0.9.0",
        envoy_tag="distroless-v1.33.2", sidecar_tag="main", sidecar_args=args,
    ))
    assert args != list(pd_serving.SIDECAR_ARGS)
    r = await admin_client.post("/api/model-deployments", json={**PD_DEPLOY, "llmd_release_id": str(release.id),
                                                                "llmd_image_tags": {"sidecar": "v0.9.1"}})
    assert r.status_code == 201
    sidecar = _applied_sidecar(k8s_mock)
    assert sidecar["image"].endswith(":v0.9.1")
    assert sidecar["args"] == args


@pytest.mark.parametrize("sidecar,args", [
    # A sidecar block that sets only env keeps the release's (router-v1) args.
    ({"env": {"A": "1"}}, None),
    # Args set in the block replace the release's.
    ({"args": ["--port=8000", "--zap-log-level=2"]}, ["--port=8000", "--zap-log-level=2"]),
])
async def test_pd_decode_sidecar_block_keeps_the_release_args_unless_it_sets_its_own(
    admin_client, k8s_mock, release_v11, sidecar, args
):
    pd_config = {"prefill": {"replicas": 1}, "decode": {"replicas": 1, "sidecar": sidecar}}
    r = await admin_client.post("/api/model-deployments", json={
        **PD_DEPLOY, "pd_config": pd_config, "llmd_release_id": str(release_v11.id),
    })
    assert r.status_code == 201, r.text
    stored = r.json()["pd_config"]["decode"]["sidecar"]
    assert ("args" in stored) is (args is not None)  # nothing stored that would pin the args
    rendered = _applied_sidecar(k8s_mock)
    if args is None:
        assert rendered["args"] == list(release_v11.sidecar_args)
        assert rendered["args"][-1] == "--secure-serving=false"
        assert {"name": "A", "value": "1"} in rendered["env"]
    else:
        assert rendered["args"] == args


async def test_sidecar_tag_on_aggregated_rejected(admin_client, default_release_v11):
    r = await admin_client.post("/api/model-deployments", json={**DEPLOY, "llmd_image_tags": {"sidecar": "x"}})
    assert r.status_code in (400, 422)


async def test_registration_preview_routes_through_router(admin_client, default_release_v11):
    r = await admin_client.post("/api/model-deployments/registration-preview", json=DEPLOY)
    assert r.json()["routing"]["mode"] == "llm-d"


# ─── around the brief ─────────────────────────────────────────────────────────


async def test_aggregated_deploy_records_its_stack_on_the_release(admin_client, mock_db, default_release_v11, k8s_mock):
    r = await admin_client.post("/api/model-deployments", json={**DEPLOY, "llmd_image_tags": {"epp": "v1.1.1"}})
    assert r.status_code == 201, r.text
    stack = next(c.args[0] for c in mock_db.add.call_args_list if isinstance(c.args[0], CustomLlmdStack))
    assert stack.llmd_release_id == default_release_v11.id
    assert (stack.chart_repo, stack.chart_name, stack.chart_version) == (
        "oci://ghcr.io/llm-d/charts", "llm-d-router-standalone", "v1.1.0",
    )
    assert (stack.epp_registry, stack.epp_repository, stack.epp_tag) == (
        "ghcr.io", "llm-d/llm-d-router-endpoint-picker", "v1.1.1",
    )
    router = stack.helm_values["router"]
    assert router["epp"]["image"]["tag"] == "v1.1.1"
    assert router["proxy"]["presets"]["envoy"]["image"] == "docker.io/envoyproxy/envoy:distroless-v1.40.2"
    assert router["proxy"]["configMap"]["name"] == f"{stack.argo_app_name}-envoy"
    assert k8s_mock.apply_stack.await_args.kwargs.get("ingress", True) is True
    body = r.json()
    assert body["llmd_image_tags"] == {"epp": "v1.1.1", "envoy": "distroless-v1.40.2"}
    assert body["router_cutover_pending"] is False and "aggregated_router" not in body


async def test_recipe_without_a_router_deploys_the_default_features(admin_client, default_release_v11, db_rows):
    recipe = _router_recipe(db_rows, None)
    r = await admin_client.post("/api/model-deployments", json={**DEPLOY, "recipe_id": str(recipe.id),
                                                                "router": {"features": {"load_balance": {}}}})
    assert r.status_code == 201, r.text
    assert r.json()["router"] == llmd_features.normalize_router(
        None, mode="aggregated", engine="vllm", feature_set="router-v1",
    )


async def test_body_router_is_used_without_a_recipe(admin_client, default_release_v11):
    r = await admin_client.post("/api/model-deployments", json={**DEPLOY, "router": {"features": {"load_balance": {}}}})
    assert r.status_code == 201, r.text
    assert r.json()["router"]["features"].keys() == {"load_balance"}


async def test_unknown_release_is_rejected(admin_client, default_release_v11, k8s_mock):
    r = await admin_client.post("/api/model-deployments", json={**DEPLOY, "llmd_release_id": str(uuid.uuid4())})
    assert r.status_code == 400 and "Unknown llm-d release" in r.text
    k8s_mock.create_or_patch.assert_not_awaited()


async def test_no_default_release_is_503(admin_client, monkeypatch):
    monkeypatch.setattr(llmd_releases, "default_release", AsyncMock(side_effect=HTTPException(503, "No default")))
    r = await admin_client.post("/api/model-deployments", json=DEPLOY)
    assert r.status_code == 503


async def test_aggregated_request_cannot_link_a_stack(admin_client, default_release_v11):
    r = await admin_client.post("/api/model-deployments", json={**DEPLOY, "router_stack_id": str(uuid.uuid4())})
    assert r.status_code == 422


async def test_legacy_aggregated_router_key_is_not_a_field(admin_client, default_release_v11):
    r = await admin_client.post("/api/model-deployments", json={**DEPLOY, "aggregated_router": None})
    assert r.status_code == 201, r.text
    assert r.json()["router"]["features"].keys() == {"load_balance", "prefix_cache"}


async def test_pd_router_stack_comes_from_the_release(admin_client, mock_db, env_release_v09):
    body = {**PD_DEPLOY, "llmd_release_id": str(env_release_v09.id)}
    r = await admin_client.post("/api/model-deployments", json=body)
    assert r.status_code == 201, r.text
    stack = next(c.args[0] for c in mock_db.add.call_args_list if isinstance(c.args[0], CustomLlmdStack))
    assert stack.llmd_release_id == env_release_v09.id and stack.chart_version == "v0.9.0"
    assert stack.epp_tag == "v0.9.0"
    epp = stack.helm_values["router"]["epp"]
    config = epp["pluginsCustomConfig"]["pd-config.yaml"]
    assert config.startswith("apiVersion: llm-d.ai/v1alpha1\n") and "peakPrefillThroughput: 33821" in config
    assert stack.helm_values["router"]["modelServers"]["matchLabels"] == {"llm-d.ai/model": "glm"}
    assert r.json()["llmd_image_tags"] == {"epp": "v0.9.0", "envoy": "distroless-v1.33.2", "sidecar": "main"}


# ─── services ─────────────────────────────────────────────────────────────────


def _routed(release, **kw):
    tags = llmd_releases.image_tags(release, None, pd=False)
    router = llmd_features.default_router("aggregated", release.feature_set)
    return _row(router=router, llmd_release_id=release.id, llmd_image_tags=tags, **kw)


@pytest.mark.parametrize("release_id,pending,ingress", [(None, False, True), ("x", False, False), ("x", True, True)])
def test_model_ingress_only_without_a_router_or_while_cutting_over(release_id, pending, ingress):
    dep = _row(llmd_release_id=release_id, router_cutover_pending=pending)
    assert any(m["kind"] == "Ingress" for m in build_all(dep)) is ingress
    assert aggregated_router.enabled(dep) is (release_id is not None)


def test_pd_is_never_an_aggregated_router():
    dep = _row(serving_mode="pd", llmd_release_id=uuid.uuid4())
    assert not aggregated_router.enabled(dep) and aggregated_router.routed(dep)


def test_sidecar_args_recipe_then_release_then_portal():
    assert pd_serving.sidecar_container("img", {"args": ["--port=8000"]}, ["--port=8000", "--x"])["args"] == [
        "--port=8000",
    ]
    assert pd_serving.sidecar_container("img", None, ["--port=8000", "--x"])["args"] == ["--port=8000", "--x"]
    assert pd_serving.sidecar_container("img", None, None)["args"] == list(pd_serving.SIDECAR_ARGS)


async def test_prepare_patches_only_model_servers_unless_rerendered(default_release_v11):
    old = _release(name="old", chart_version="v1.0.0", epp_tag="v1.0.0", envoy_tag="distroless-v1.33.2")
    dep = _routed(old, engine_args={"port": 8100})
    saved = {old.id: old, default_release_v11.id: default_release_v11}
    db = AsyncMock()
    db.scalar.return_value = None
    db.add = MagicMock(side_effect=lambda stack: saved.update({stack.id: stack}))
    db.get.side_effect = lambda _, id: saved.get(id)
    stack = await aggregated_router.prepare(db, dep)
    assert stack.llmd_release_id == old.id and stack.chart_version == "v1.0.0"

    dep.engine_args = {"port": 8200}
    dep.llmd_release_id = default_release_v11.id
    dep.llmd_image_tags = llmd_releases.image_tags(default_release_v11, None, pd=False)
    same = await aggregated_router.prepare(db, dep)
    assert same is stack and stack.llmd_release_id == old.id and stack.chart_version == "v1.0.0"
    assert stack.helm_values["router"]["epp"]["image"]["tag"] == "v1.0.0"
    assert stack.helm_values["router"]["modelServers"]["targetPorts"] == [{"number": 8200}]
    assert stack.values_snapshot["router"]["modelServers"]["targetPorts"] == [{"number": 8200}]

    again = await aggregated_router.prepare(db, dep, rerender=True)
    assert again is stack and stack.llmd_release_id == default_release_v11.id
    assert (stack.chart_version, stack.epp_tag) == ("v1.1.0", "v1.1.0")
    assert stack.helm_values["router"]["epp"]["image"]["tag"] == "v1.1.0"
    assert stack.values_snapshot == stack.helm_values
    assert stack.helm_values["router"]["proxy"]["configMap"]["name"] == f"{stack.argo_app_name}-envoy"


async def test_sync_can_leave_the_router_ingress_out(monkeypatch, default_release_v11):
    dep = _routed(default_release_v11)
    db = AsyncMock()
    apply = AsyncMock()
    monkeypatch.setattr(llmd_stacks, "apply_stack", apply)
    stack = types.SimpleNamespace(name="s")
    await aggregated_router.sync(db, dep, reserved=stack, ingress=False)
    apply.assert_awaited_once_with(db, stack, ingress=False)


async def test_apply_stack_without_ingress_applies_only_the_application(monkeypatch, default_release_v11):
    stack = aggregated_router.stack_for(_routed(default_release_v11), default_release_v11)
    control, target = AsyncMock(), AsyncMock()
    monkeypatch.setattr(llmd_stacks, "argocd_placement_for", AsyncMock(return_value=(control, "argocd", "cluster")))
    monkeypatch.setattr(llmd_stacks, "k8s_for_cluster", AsyncMock(return_value=target))
    await APPLY_STACK(AsyncMock(), stack, ingress=False)
    control.apply_application.assert_awaited_once()
    target.create_or_patch.assert_not_awaited()
    await APPLY_STACK(AsyncMock(), stack)
    assert target.create_or_patch.await_args.args[1][0]["kind"] == "Ingress"

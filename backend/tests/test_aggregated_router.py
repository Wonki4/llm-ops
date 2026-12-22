"""Every aggregated deployment owns its llm-d router: features from the recipe, chart and images
from the release it records, and the target (its pods, its port) from the deployment."""

import copy
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from fastapi import HTTPException

from app.api.model_deployments import CreateDeploymentRequest, _resolve_router
from app.db.models.custom_llmd_release import CustomLlmdRelease
from app.db.models.custom_serving_recipe import CustomServingRecipe
from app.jobs.reconcile_deployments import _router_target
from app.services import aggregated_router, llmd_features, llmd_releases, llmd_stacks, recipe_reapply
from app.services.llmd_manifests import llmd_service_name
from app.services.model_deployment_manifests import build_all
from tests.test_deployment_reapply import _recipe, _row
from tests.test_storage_recipes_deployments import DEPLOY


def _routed(release, router=None, tags=None, **kw):
    """A deployment row that records ``release`` (its own router, no model Ingress)."""
    router = router if router is not None else llmd_features.default_router("aggregated", release.feature_set)
    return _row(
        router=router, llmd_release_id=release.id,
        llmd_image_tags=llmd_releases.image_tags(release, tags, pd=False), **kw,
    )


async def test_chart_and_images_match_editor_preview_and_application(client_for_user, super_user, monkeypatch):
    from app.api.llmd import _serialize

    release = CustomLlmdRelease(
        id=uuid.uuid4(), name="v1.0.0", chart_repo="oci://x", chart_name="c", chart_version="v1.0.0",
        feature_set="router-v1", epp_registry="ghcr.io", epp_repository="llm-d/llm-d-router-endpoint-picker",
        epp_tag="v1.0.0", envoy_repository="docker.io/envoyproxy/envoy", envoy_tag="distroless-v1.33.2",
        sidecar_repository="ghcr.io/llm-d/sidecar", sidecar_tag="v1.0.0", sidecar_args=[],
    )
    monkeypatch.setattr(llmd_releases, "default_release", AsyncMock(return_value=release))

    async with client_for_user(super_user) as client:
        endpoint = "/api/admin/serving-recipes"
        defaults = (await client.post(f"{endpoint}/router-render", json={"serving_mode": "aggregated"})).json()
        router = yaml.safe_load(defaults["values_yaml"])["router"]
        assert router["epp"]["image"]["tag"] == "v1.0.0"
        assert router["proxy"]["presets"]["envoy"]["image"] == "docker.io/envoyproxy/envoy:distroless-v1.33.2"
        # The Application installs the release's chart with the images the deployment's tags pick.
        for tags, epp, envoy in (
            (None, "v1.0.0", "distroless-v1.33.2"),
            ({"epp": "mirror", "envoy": "mirror-envoy"}, "mirror", "mirror-envoy"),
        ):
            stack = aggregated_router.stack_for(_routed(release, tags=tags), release)
            source = llmd_stacks.application_for(stack, "argocd", "cluster")["spec"]["source"]
            assert (source["repoURL"], source["chart"], source["targetRevision"]) == ("x", "c", "v1.0.0")
            assert stack.llmd_release_id == release.id
            proxy = source["helm"]["valuesObject"]["router"]["proxy"]
            assert proxy == stack.helm_values["router"]["proxy"]
            assert proxy["presets"]["envoy"]["image"] == f"docker.io/envoyproxy/envoy:{envoy}"
            assert _serialize(stack, {})["epp_image"] == f"ghcr.io/llm-d/llm-d-router-endpoint-picker:{epp}"
        # the recipe editor's preview names the default release's images (the recipe stores features, not values)
        response = await client.post(f"{endpoint}/preview", json={
            **DEPLOY, "name": "preview", "image": "test", "storages": [],
            "router": llmd_features.default_router("aggregated", "router-v1"),
        })
        assert response.status_code == 200, response.text
        assert response.json()["router_images"] == {
            "envoy": "docker.io/envoyproxy/envoy:distroless-v1.33.2",
            "epp": "ghcr.io/llm-d/llm-d-router-endpoint-picker:v1.0.0",
        }


def _without_deployment_keys(router: dict) -> dict:
    """The router values with the keys that legitimately differ between the recipe editor's
    preview and a deployment's stack removed:

    - ``modelServers.matchLabels`` / ``targetPorts``: the preview has no deployment, so it targets
      model "model" on port 8000; the stack targets this deployment's pods on its engine port.
    - ``proxy.configMap`` / ``proxy.volumes``: the stack mounts its own Envoy ConfigMap, named after
      its Argo CD Application, so routers in one namespace do not share one.
    """
    router = copy.deepcopy(router)
    for key in ("matchLabels", "targetPorts"):
        router["modelServers"].pop(key)
    for key in ("configMap", "volumes"):
        router["proxy"].pop(key, None)
    return router


@pytest.mark.parametrize(
    "epp,port", [(None, 8000), ({"replicas": 2}, 8100)]
)
async def test_preview_matches_routing(client_for_user, super_user, epp, port, default_release_v11):
    """The recipe editor's values.yaml is the router a deployment of the recipe gets (R9)."""
    router = llmd_features.default_router("aggregated", default_release_v11.feature_set)
    if epp is not None:
        router["epp"] = {**router["epp"], **epp}
    dep = _routed(default_release_v11, router=router, ingress_path="/tenant", engine_args={"port": port})
    async with client_for_user(super_user) as client:
        body = {
            **DEPLOY,
            "storages": [],
            "model_name": dep.model_name,
            "ingress_host": dep.ingress_host,
            "namespace": dep.namespace,
            "ingress_path": dep.ingress_path,
            "engine_args": dep.engine_args,
            "router": router,
        }
        preview = await client.post("/api/model-deployments/registration-preview", json=body)
        assert preview.status_code == 200, preview.text
        data = preview.json()
        assert data["api_base"] == "https://h/tenant/v1"
        assert data["routing"]["target_port"] == port
        assert data["routing"]["mode"] == "llm-d"
        recipe = await client.post("/api/admin/serving-recipes/preview", json={**body, "name": "r", "image": "test"})
        assert recipe.status_code == 200, recipe.text
        rendered = {m["kind"]: yaml.safe_load(m["yaml"]) for m in recipe.json()["manifests"]}
    stack = aggregated_router.stack_for(dep, default_release_v11)
    values = stack.helm_values["router"]
    assert values["modelServers"] == {
        "type": "vllm",
        "matchLabels": {"llm-d.ai/model": dep.model_name},
        "targetPorts": [{"number": port}],
    }
    assert values["epp"]["replicas"] == (2 if epp else 1)
    previewed = rendered["values.yaml"]["router"]
    assert previewed["modelServers"]["matchLabels"] == {"llm-d.ai/model": "model"}
    assert previewed["modelServers"]["targetPorts"] == [{"number": 8000}]
    assert _without_deployment_keys(previewed) == _without_deployment_keys(values)
    # The router is the only entry: its Ingress reaches the EPP's Service, and the model has none.
    assert data["ingress"] == llmd_stacks.ingress_for(stack)
    backend = data["ingress"]["spec"]["rules"][0]["http"]["paths"][0]["backend"]
    assert backend["service"]["name"] == llmd_service_name(stack)
    assert not [m for m in build_all(dep) if m["kind"] == "Ingress"]
    assert "Ingress" not in rendered


@pytest.mark.parametrize(
    "values",
    [
        {"modelServers": {"matchLabels": {"llm-d.ai/model": "other"}}},
        {"modelServers": {"targetPorts": [{"number": 8001}]}},
        {"epp": {"flags": {"endpoint-selector": "app=other"}}},
        {"proxy": {"mode": "service"}},
    ],
)
async def test_conflicting_target_is_rejected(values, client_for_user, super_user, default_release_v11):
    """Extra values cannot point the router at other pods or turn off its Envoy sidecar."""
    router = {
        **llmd_features.default_router("aggregated", default_release_v11.feature_set),
        "extra_values": yaml.safe_dump({"router": values}),
    }
    with pytest.raises(ValueError):
        aggregated_router.stack_for(_routed(default_release_v11, router=router), default_release_v11)
    async with client_for_user(super_user) as client:
        r = await client.post(
            "/api/model-deployments/registration-preview", json={**DEPLOY, "storages": [], "router": router}
        )
    assert r.status_code == 400, r.text


async def test_partial_apply_retries_same_stack_and_updates_only_a(monkeypatch, default_release_v11):
    release = default_release_v11
    a, b = (_routed(release, model_name=name, engine_args={"port": 8100}) for name in ("a", "b"))
    db = AsyncMock()
    db.scalar.return_value = None
    saved = {}
    db.add = MagicMock(side_effect=lambda stack: saved.update({stack.id: stack}))
    db.get.side_effect = lambda model, id: release if model is CustomLlmdRelease else saved[id]
    apply = AsyncMock(side_effect=[HTTPException(502, "Argo unavailable"), None, None])
    monkeypatch.setattr(llmd_stacks, "apply_stack", apply)
    await aggregated_router.sync(db, a)
    stack_id = a.router_stack_id
    assert stack_id and await _router_target(db, a) == (None, "Argo unavailable")
    await aggregated_router.sync(db, b)
    b_values = saved[b.router_stack_id].helm_values
    a.engine_args = {"port": 8200}
    await aggregated_router.sync(db, a)
    a_proxy = saved[stack_id].helm_values["router"]["proxy"]
    b_proxy = b_values["router"]["proxy"]
    assert a_proxy["configMap"]["name"] != b_proxy["configMap"]["name"]
    for proxy in (a_proxy, b_proxy):
        assert proxy["volumes"][0]["configMap"]["name"] == proxy["configMap"]["name"]
    assert a.router_stack_id == stack_id != b.router_stack_id
    assert a.router_apply_error is None and len(saved) == 2
    assert saved[stack_id].helm_values["router"]["modelServers"]["targetPorts"] == [{"number": 8200}]
    assert b_values["router"]["modelServers"] == {
        "type": "vllm",
        "targetPorts": [{"number": 8100}],
        "matchLabels": {"llm-d.ai/model": "b"},
    }
    assert "aggregated_router" not in recipe_reapply.recipe_values(_recipe(), a)
    state = {"sync_status": "OutOfSync", "health_status": "Healthy", "status_message": "waiting for sync"}
    monkeypatch.setattr(llmd_stacks, "live_status", AsyncMock(return_value=state))
    base, reason = await _router_target(db, a)
    assert base is None and "waiting for sync" in reason
    state["sync_status"] = "Synced"
    assert await _router_target(db, a) == ("https://h", None)


async def test_recipe_router_wins_over_the_request_and_is_snapshotted(mock_db, db_rows, default_release_v11):
    """With a recipe, the deployment records the recipe's router (normalized, as a copy); a
    recipe without one gets the mode's defaults; without a recipe, the request's router."""
    fs = default_release_v11.feature_set
    recipe_router = llmd_features.default_router("aggregated", fs)
    recipe_router["epp"] = {**recipe_router["epp"], "replicas": 2}
    recipe = _recipe(router=recipe_router)
    db_rows[(CustomServingRecipe, recipe.id)] = recipe
    asked = llmd_features.default_router("aggregated", fs)
    asked["proxy"] = {"resources": {"requests": {"cpu": "1"}}}

    with_recipe = CreateDeploymentRequest(**DEPLOY, recipe_id=str(recipe.id), router=asked)
    router, release, tags = await _resolve_router(mock_db, with_recipe)
    assert router["epp"]["replicas"] == 2 and router["proxy"] == recipe_router["proxy"]
    assert release is default_release_v11 and tags == {"epp": "v1.1.0", "envoy": "distroless-v1.40.2"}
    recipe.router["epp"]["replicas"] = 3
    assert router["epp"]["replicas"] == 2

    recipe.router = None
    router, _, _ = await _resolve_router(mock_db, with_recipe)
    assert router == llmd_features.normalize_router(
        llmd_features.default_router("aggregated", fs), mode="aggregated", engine="vllm", feature_set=fs
    )

    router, _, _ = await _resolve_router(mock_db, CreateDeploymentRequest(**DEPLOY, router=asked))
    assert router["proxy"] == {"resources": {"requests": {"cpu": "1"}}}


async def test_dedicated_router_blocks_another_stack_owner_and_stale_health(monkeypatch, default_release_v11):
    stack = aggregated_router.stack_for(_routed(default_release_v11), default_release_v11)
    db = AsyncMock()
    db.scalar.return_value = "owner-id"
    with pytest.raises(HTTPException) as caught:
        await llmd_stacks.require_independent(db, stack)
    assert caught.value.status_code == 409
    k8s = AsyncMock()
    monkeypatch.setattr(llmd_stacks, "argocd_placement_for", AsyncMock(return_value=(k8s, "argocd", "cluster")))
    sync = {"status": "Synced", "comparedTo": {"source": {"helm": {"valuesObject": {}}}}}
    k8s.get_application.return_value = {"status": {"sync": sync, "health": {"status": "Healthy"}}}
    assert (await llmd_stacks.live_status(db, stack))["sync_status"] == "OutOfSync"
    sync["comparedTo"]["source"]["helm"]["valuesObject"] = stack.values_snapshot
    assert (await llmd_stacks.live_status(db, stack))["sync_status"] == "Synced"

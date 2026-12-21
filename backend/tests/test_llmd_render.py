"""Router values renderer, owned-key check and the router-render API."""

import uuid

import pytest
import yaml

from app.db.models.custom_llmd_release import CustomLlmdRelease
from app.services import llmd_features, llmd_releases, llmd_render
from app.services.model_deployment_manifests import LABEL_LLMD_MODEL
from app.services.serving_names import model_label


def _release(tag: str, envoy_tag: str) -> CustomLlmdRelease:
    return CustomLlmdRelease(
        id=uuid.uuid4(), name=f"llm-d-{tag}", chart_repo="oci://ghcr.io/llm-d/charts",
        chart_name="llm-d-router-standalone", chart_version=tag, feature_set="router-v1",
        epp_registry="ghcr.io", epp_repository="llm-d/llm-d-router-endpoint-picker", epp_tag=tag,
        envoy_repository="docker.io/envoyproxy/envoy", envoy_tag=envoy_tag,
        sidecar_repository="ghcr.io/llm-d/llm-d-router-disagg-sidecar", sidecar_tag=tag,
        sidecar_args=["--port=8000"], is_default=False, archived=False,
    )


@pytest.fixture
def release_v10():
    return _release("v1.0.0", "distroless-v1.33.2")


@pytest.fixture
def release_v11():
    return _release("v1.1.0", "distroless-v1.40.2")


@pytest.fixture
def default_release_v11(release_v11, monkeypatch):
    async def _default(db):
        return release_v11

    monkeypatch.setattr(llmd_releases, "default_release", _default)
    return release_v11


def test_router_values_aggregated_v11(release_v11):
    router = llmd_features.default_router("aggregated", "router-v1")
    v = llmd_render.router_values(router=router, mode="aggregated", release=release_v11,
                                  tags=llmd_releases.image_tags(release_v11, None, pd=False),
                                  model_name="Qwen/Qwen3", engine="vllm", port=8100, served_model="qwen")
    r = v["router"]
    assert r["epp"]["image"] == {"registry": "ghcr.io", "repository": "llm-d/llm-d-router-endpoint-picker",
                                 "tag": "v1.1.0", "pullPolicy": "IfNotPresent"}
    assert r["proxy"]["presets"]["envoy"]["image"] == "docker.io/envoyproxy/envoy:distroless-v1.40.2"
    assert r["modelServers"] == {"type": "vllm", "matchLabels": {LABEL_LLMD_MODEL: model_label("Qwen/Qwen3")},
                                 "targetPorts": [{"number": 8100}]}
    assert r["inferencePool"] == {"create": False} and r["epp"]["haMode"] == "all-active"
    assert r["epp"]["pluginsConfigFile"] == "epp-config.yaml"
    assert list(r["epp"]["pluginsCustomConfig"]) == ["epp-config.yaml"]


def test_ha_mode_is_left_out_for_feature_sets_without_it(release_v11):
    release_v11.feature_set = "router-v0.9"
    v = llmd_render.router_values(router=None, mode="aggregated", release=release_v11,
                                  tags=llmd_releases.image_tags(release_v11, None, pd=False),
                                  model_name="m", engine="vllm", port=8000, served_model="m")
    assert "haMode" not in v["router"]["epp"]


def test_v10_and_v11_differ_only_in_images(release_v10, release_v11):
    def render(rel):
        return llmd_render.router_values(router=llmd_features.default_router("pd", "router-v1"), mode="pd",
                                         release=rel, tags=llmd_releases.image_tags(rel, None, pd=True),
                                         model_name="m", engine="vllm", port=8000, served_model="m")
    a, b = render(release_v10), render(release_v11)
    assert a["router"]["epp"]["pluginsCustomConfig"] == b["router"]["epp"]["pluginsCustomConfig"]
    assert a["router"]["epp"]["pluginsConfigFile"] == "pd-config.yaml"
    assert a["router"]["epp"]["image"]["tag"] != b["router"]["epp"]["image"]["tag"]
    assert a["router"]["proxy"]["presets"]["envoy"]["image"] != b["router"]["proxy"]["presets"]["envoy"]["image"]


def test_deploy_tags_override_release(release_v11):
    tags = llmd_releases.image_tags(release_v11, {"epp": "v1.1.1"}, pd=False)
    v = llmd_render.router_values(router=llmd_features.default_router("aggregated", "router-v1"),
                                  mode="aggregated", release=release_v11, tags=tags, model_name="m",
                                  engine="vllm", port=8000, served_model="m")
    assert v["router"]["epp"]["image"]["tag"] == "v1.1.1"


def test_extra_values_merge_and_cannot_beat_owned_keys(release_v11):
    router = llmd_features.default_router("aggregated", "router-v1")
    router["extra_values"] = "router:\n  epp:\n    tolerations: [{key: gpu}]\n"
    v = llmd_render.router_values(router=router, mode="aggregated", release=release_v11,
                                  tags={"epp": "v1.1.0", "envoy": "x"}, model_name="m", engine="vllm",
                                  port=8000, served_model="m")
    assert v["router"]["epp"]["tolerations"] == [{"key": "gpu"}]
    assert v["router"]["epp"]["image"]["tag"] == "v1.1.0"


def test_router_values_does_not_mutate_the_router(release_v11):
    router = llmd_features.default_router("aggregated", "router-v1")
    router["extra_values"] = "router:\n  epp:\n    tolerations: [{key: gpu}]\n"
    before = yaml.safe_dump(router)
    llmd_render.router_values(router=router, mode="aggregated", release=release_v11,
                              tags=llmd_releases.image_tags(release_v11, None, pd=False), model_name="m",
                              engine="vllm", port=8000, served_model="m")
    llmd_render.render_preview(router, mode="aggregated", engine="vllm", release=release_v11)
    assert yaml.safe_dump(router) == before


@pytest.mark.parametrize("extra", [
    "router: {epp: {image: {tag: x}}}",
    "router: {epp: {image: x}}",
    "router: {modelServers: {matchLabels: {a: b}}}",
    "router: {modelServers: x}",
    "router: {epp: {pluginsCustomConfig: {a: b}}}",
    "router: {epp: {flags: {pool-name: x}}}",
    "router: {proxy: {configMap: {name: x}}}",
])
def test_owned_paths_rejected(extra):
    router = {**llmd_features.default_router("aggregated", "router-v1"), "extra_values": extra}
    with pytest.raises(ValueError, match="owns"):
        llmd_features.normalize_router(router, mode="aggregated", engine="vllm", feature_set="router-v1")


def test_unowned_siblings_are_allowed():
    router = {**llmd_features.default_router("aggregated", "router-v1"),
              "extra_values": "router: {epp: {flags: {v: 3}, tolerations: []}, modelServers: {extra: 1}}"}
    out = llmd_features.normalize_router(router, mode="aggregated", engine="vllm", feature_set="router-v1")
    assert out["extra_values"] == router["extra_values"]


def test_blank_extra_values_become_none():
    router = {**llmd_features.default_router("aggregated", "router-v1"), "extra_values": "  \n"}
    out = llmd_features.normalize_router(router, mode="aggregated", engine="vllm", feature_set="router-v1")
    assert out["extra_values"] is None


def test_extra_values_must_be_a_mapping():
    router = {**llmd_features.default_router("aggregated", "router-v1"), "extra_values": "- a\n- b"}
    with pytest.raises(ValueError, match="mapping"):
        llmd_features.normalize_router(router, mode="aggregated", engine="vllm", feature_set="router-v1")


def test_unknown_feature_set_of_any_type_is_a_value_error():
    with pytest.raises(ValueError):
        llmd_features.get([])
    router = {**llmd_features.default_router("aggregated", "router-v1"), "advanced": {"feature_set": [], "epp_config": "x"}}
    with pytest.raises(ValueError):
        llmd_features.normalize_router(router, mode="aggregated", engine="vllm", feature_set="router-v1")


async def test_router_render_api(admin_client, default_release_v11):
    r = await admin_client.post("/api/admin/serving-recipes/router-render",
                                json={"router": None, "serving_mode": "pd", "engine": "vllm"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["feature_set"] == "router-v1" and "pd-config.yaml" in body["values_yaml"]
    assert body["release_id"] == str(default_release_v11.id)
    assert body["epp_config_yaml"].startswith("apiVersion: llm-d.ai/v1\n")
    assert body["warnings"] == []
    bad = await admin_client.post("/api/admin/serving-recipes/router-render",
                                  json={"router": {"features": {"nope": {}}}, "serving_mode": "pd", "engine": "vllm"})
    assert bad.status_code == 400


async def test_router_render_api_rejects_unhashable_feature_set(admin_client, default_release_v11):
    r = await admin_client.post("/api/admin/serving-recipes/router-render", json={
        "router": {"advanced": {"feature_set": [], "epp_config": "kind: EndpointPickerConfig"}},
        "serving_mode": "aggregated", "engine": "vllm"})
    assert r.status_code == 400


async def test_router_render_api_rejects_bad_mode(admin_client, default_release_v11):
    r = await admin_client.post("/api/admin/serving-recipes/router-render",
                                json={"router": None, "serving_mode": "bogus", "engine": "vllm"})
    assert r.status_code == 422


async def test_router_render_warns_on_moving_tags(admin_client, default_release_v11):
    default_release_v11.epp_tag = "main"
    r = await admin_client.post("/api/admin/serving-recipes/router-render",
                                json={"router": None, "serving_mode": "aggregated", "engine": "vllm"})
    assert r.status_code == 200, r.text
    assert r.json()["warnings"] == ["epp"]

"""What a router feature can declare beyond EPP plugins: plugin names, a picker, a minimum chart
version, images and chart values. Tried with a feature that exists only here (tests/llmd_trial.py)."""

import uuid
from types import SimpleNamespace

import pytest
import yaml
from fastapi import HTTPException

from app.db.models.custom_llmd_release import CustomLlmdRelease
from app.services import deployment_capacity, llmd_features, llmd_releases, llmd_render
from app.services.llmd_features.model import Feature, FeatureSet, ImageSlot, InputField, RenderCtx
from app.services.llmd_features.router_v09 import ROUTER_V09
from app.services.llmd_features.router_v1 import ROUTER_V1
from tests.llmd_trial import trial_set

# What chart v1.1.0 writes for the predictor, less the plugins the trial feature leaves out.
# The EPP v1.1.0 accepts exactly this text (`--validate-config`).
PREDICTOR_CONFIG = """apiVersion: llm-d.ai/v1
kind: EndpointPickerConfig
plugins:
- type: predicted-latency-producer
- name: strict-affinity-filter
  type: prefix-cache-affinity-filter
  parameters:
    affinityThreshold: 0.99
    ttftSource: latencyPredictor
    maxTTFTPenaltyMs: 5000
- type: slo-headroom-tier-filter
- name: loose-affinity-filter
  type: prefix-cache-affinity-filter
  parameters:
    affinityThreshold: 0.8
    ttftSource: latencyPredictor
    maxTTFTPenaltyMs: 5000
- type: latency-scorer
- type: latency-slo-admitter
- type: weighted-random-picker
schedulingProfiles:
- name: default
  plugins:
  - pluginRef: strict-affinity-filter
  - pluginRef: slo-headroom-tier-filter
  - pluginRef: loose-affinity-filter
  - pluginRef: latency-scorer
  - pluginRef: weighted-random-picker
"""

TRIAL_ROUTER = {"features": {"predicted_latency": {}}}

TRAIN = {"registry": "ghcr.io/llm-d", "repository": "llm-d-latency-predictor-training-server", "tag": "v1.1.0"}
PREDICT = {"registry": "ghcr.io/llm-d", "repository": "llm-d-latency-predictor-prediction-server", "tag": "v1.1.0"}
BOTH = {"latency_training": TRAIN, "latency_prediction": PREDICT}


def _release(extra_images: dict | None = None, chart_version: str = "v1.1.0") -> CustomLlmdRelease:
    return CustomLlmdRelease(
        id=uuid.uuid4(), name="llm-d-v1.1.0", chart_repo="oci://ghcr.io/llm-d/charts",
        chart_name="llm-d-router-standalone", chart_version=chart_version, feature_set="router-v1",
        epp_registry="ghcr.io", epp_repository="llm-d/llm-d-router-endpoint-picker", epp_tag="v1.1.0",
        envoy_repository="docker.io/envoyproxy/envoy", envoy_tag="distroless-v1.40.2",
        sidecar_repository="ghcr.io/llm-d/llm-d-router-disagg-sidecar", sidecar_tag="v1.1.0",
        sidecar_args=["--port=8000"], is_default=False, archived=False, extra_images=extra_images,
    )


def test_the_trial_feature_writes_the_predictor_config(llmd_trial):
    text = llmd_features.render_epp_config(TRIAL_ROUTER, mode="aggregated", feature_set="router-v1")
    assert text == PREDICTOR_CONFIG


def test_a_plugin_added_twice_under_one_name_stays_once():
    ctx = RenderCtx("aggregated", "model")
    ctx.add_plugin(RenderCtx.FILTER, "prefix-cache-affinity-filter", {"affinityThreshold": 0.99}, name="a")
    ctx.add_plugin(RenderCtx.FILTER, "prefix-cache-affinity-filter", {"affinityThreshold": 0.8}, name="a")
    assert [plugin for _, plugin in ctx.plugins] == [
        {"name": "a", "type": "prefix-cache-affinity-filter", "parameters": {"affinityThreshold": 0.99}}
    ]


def test_two_different_pickers_are_refused():
    ctx = RenderCtx("aggregated", "model")
    ctx.set_picker("a")
    ctx.set_picker("a")
    with pytest.raises(ValueError, match="different pickers: a, b"):
        ctx.set_picker("b")


def test_the_same_picker_with_other_parameters_is_refused():
    ctx = RenderCtx("aggregated", "model")
    ctx.set_picker("a", {"n": 1})
    with pytest.raises(ValueError, match="different pickers"):
        ctx.set_picker("a", {"n": 2})


def test_a_features_picker_ends_every_profile(monkeypatch):
    def _contribute(values, ctx):
        ctx.set_picker("weighted-random-picker", {"n": 2})

    feature = Feature(key="pick", label_key="x", modes=frozenset({"pd"}), fields=(), contribute=_contribute)
    made_up = FeatureSet(name="made-up", api_version="llm-d.ai/v1", features={"pick": feature}, default_sidecar_args=())
    monkeypatch.setitem(llmd_features.FEATURE_SETS, "made-up", made_up)

    text = llmd_features.render_epp_config({"features": {"pick": {}}}, mode="pd", feature_set="made-up")

    config = yaml.safe_load(text)
    assert config["plugins"] == [{"type": "weighted-random-picker", "parameters": {"n": 2}}]
    assert config["schedulingProfiles"] == [
        {"name": "prefill", "plugins": [{"pluginRef": "weighted-random-picker"}]},
        {"name": "decode", "plugins": [{"pluginRef": "weighted-random-picker"}]},
    ]


def test_the_catalog_tells_what_a_feature_needs(llmd_trial):
    sets = {fs["name"]: fs for fs in llmd_features.feature_sets_payload()}
    features = {feature["key"]: feature for feature in sets["router-v1"]["features"]}
    assert features["predicted_latency"]["min_chart_version"] == "v1.1.0"
    assert features["predicted_latency"]["images"] == ["latency_training", "latency_prediction"]
    assert features["load_balance"]["min_chart_version"] is None
    assert features["load_balance"]["images"] == []
    assert sets["router-v1"]["images"] == [
        {"key": "latency_training", "label_key": "llmd.image.latencyTraining"},
        {"key": "latency_prediction", "label_key": "llmd.image.latencyPrediction"},
    ]
    assert sets["router-v0.9"]["images"] == []


@pytest.mark.parametrize("fs", [ROUTER_V09, ROUTER_V1, trial_set()], ids=["router-v0.9", "router-v1", "trial"])
def test_every_feature_names_only_images_its_set_declares(fs):
    for feature in fs.features.values():
        assert set(feature.images) <= set(fs.images), feature.key


# --- a feature the release cannot take is refused at deploy ---


def _check(chart_version: str, release_images=()) -> None:
    llmd_features.check_release(
        TRIAL_ROUTER, mode="aggregated", feature_set="router-v1", chart_version=chart_version,
        release_images=release_images,
    )


def test_a_feature_is_refused_on_a_chart_older_than_it_needs(llmd_trial):
    with pytest.raises(ValueError) as refused:
        _check("v1.0.0", BOTH)
    assert str(refused.value) == "predicted_latency needs chart version v1.1.0 or newer (release is v1.0.0)"


def test_a_feature_is_refused_on_a_release_without_its_image(llmd_trial):
    with pytest.raises(ValueError) as refused:
        _check("v1.1.0")
    assert str(refused.value) == "predicted_latency needs the image 'latency_training', which the release does not have"
    with pytest.raises(ValueError) as refused:
        _check("v1.1.0", {"latency_training": TRAIN})
    assert str(refused.value) == (
        "predicted_latency needs the image 'latency_prediction', which the release does not have"
    )
    _check("v1.1.0", BOTH)


def test_the_default_router_needs_no_extra_image(llmd_trial):
    router = llmd_features.default_router("aggregated", "router-v1")
    llmd_features.check_release(router, mode="aggregated", feature_set="router-v1", chart_version="v1.0.0")


def test_a_changed_deployment_is_checked_against_the_images_of_its_release(llmd_trial):
    from app.api.model_deployments import _checked_router

    with pytest.raises(ValueError, match="needs the image 'latency_training', which the release does not have"):
        _checked_router(TRIAL_ROUTER, mode="aggregated", engine="vllm", release=_release())
    router = _checked_router(TRIAL_ROUTER, mode="aggregated", engine="vllm", release=_release(BOTH))
    assert router["features"] == {"predicted_latency": {}}


async def test_a_new_deployment_is_checked_against_the_images_of_its_release(
    mock_db, db_rows, default_release_v11, llmd_trial
):
    from app.api.model_deployments import CreateDeploymentRequest, _resolve_router
    from tests.test_storage_recipes_deployments import DEPLOY

    body = CreateDeploymentRequest(**DEPLOY, router=TRIAL_ROUTER)
    with pytest.raises(HTTPException) as refused:
        await _resolve_router(mock_db, body)
    assert (refused.value.status_code, refused.value.detail) == (
        400, "predicted_latency needs the image 'latency_training', which the release does not have",
    )

    default_release_v11.extra_images = dict(BOTH)
    router, release, tags = await _resolve_router(mock_db, body)
    assert router["features"] == {"predicted_latency": {}}
    assert release is default_release_v11
    assert tags["latency_training"] == "v1.1.0"


# --- a feature's chart values and images reach the router values ---


def _values(router, release, tags=None, engine="vllm"):
    return llmd_render.router_values(
        router=router, mode="aggregated", release=release,
        tags=tags if tags is not None else llmd_releases.image_tags(release, None, pd=False),
        model_name="Qwen/Qwen3", engine=engine, port=8000, served_model="qwen",
    )


def _normalized(extra_values: str, feature_set: str = "router-v1", features: dict | None = None) -> dict:
    router = {"features": features or TRIAL_ROUTER["features"], "extra_values": extra_values}
    return llmd_features.normalize_router(router, mode="aggregated", engine="vllm", feature_set=feature_set)


def _writes(key: str, values: dict, **kw) -> Feature:
    """A made-up feature that adds ``values`` to the chart values."""
    modes = frozenset({"aggregated"})
    return Feature(key=key, label_key=key, modes=modes, fields=(), chart_values=lambda inputs, ctx: values, **kw)


def _made_up(monkeypatch, *features: Feature, images: dict | None = None) -> str:
    """A feature set named ``made-up`` that holds ``features``, for one test."""
    made_up = FeatureSet(
        name="made-up", api_version="llm-d.ai/v1", features={f.key: f for f in features}, default_sidecar_args=(),
        images=images or {},
    )
    monkeypatch.setitem(llmd_features.FEATURE_SETS, made_up.name, made_up)
    return made_up.name


def test_a_feature_adds_its_values_and_its_images(llmd_trial):
    release = _release(BOTH)
    assert _values(TRIAL_ROUTER, release)["router"]["latencyPredictor"] == {
        "enabled": True,
        "trainingServer": {"image": {
            "registry": "ghcr.io/llm-d", "repository": "llm-d-latency-predictor-training-server", "tag": "v1.1.0",
            "pullPolicy": "IfNotPresent",
        }},
        "predictionServers": {"image": {
            "registry": "ghcr.io/llm-d", "repository": "llm-d-latency-predictor-prediction-server", "tag": "v1.1.0",
            "pullPolicy": "IfNotPresent",
        }},
    }


def test_a_deployments_tag_reaches_the_features_image(llmd_trial):
    release = _release(BOTH)
    tags = llmd_releases.image_tags(release, {"latency_training": "v9"}, pd=False)
    predictor = _values(TRIAL_ROUTER, release, tags)["router"]["latencyPredictor"]
    assert predictor["trainingServer"]["image"]["tag"] == "v9"
    assert predictor["predictionServers"]["image"]["tag"] == "v1.1.0"


def test_an_image_is_written_in_the_charts_order_whatever_order_it_is_stored_in(llmd_trial):
    stored = {slot: dict(sorted(image.items(), reverse=True)) for slot, image in BOTH.items()}  # as JSONB may return
    image = _values(TRIAL_ROUTER, _release(stored))["router"]["latencyPredictor"]["trainingServer"]["image"]
    assert list(image) == ["registry", "repository", "tag", "pullPolicy"]


def test_a_router_without_the_feature_gets_neither_its_values_nor_its_images(llmd_trial):
    router = llmd_features.default_router("aggregated", "router-v1")
    assert "latencyPredictor" not in _values(router, _release(BOTH))["router"]


def test_the_render_refuses_a_feature_whose_image_the_release_lacks(llmd_trial):
    with pytest.raises(ValueError) as refused:
        _values(TRIAL_ROUTER, _release())
    assert str(refused.value) == "predicted_latency needs the image 'latency_training', which the release does not have"


def test_extra_values_cannot_set_what_a_feature_sets(llmd_trial):
    with pytest.raises(ValueError) as refused:
        _normalized("router:\n  latencyPredictor:\n    enabled: false\n")
    assert str(refused.value) == (
        "extra_values cannot set router.latencyPredictor.enabled; the feature predicted_latency sets it"
    )
    above = "router:\n  latencyPredictor: null\n"
    image_tag = "router:\n  latencyPredictor:\n    trainingServer:\n      image:\n        tag: mine\n"
    for extra in (above, image_tag):
        with pytest.raises(ValueError, match="the feature predicted_latency sets it$"):
            _normalized(extra)
    with pytest.raises(ValueError, match="router.latencyPredictor.trainingServer.image; the feature predicted_latency"):
        _values({**TRIAL_ROUTER, "extra_values": image_tag}, _release(BOTH))


def test_extra_values_still_set_what_the_feature_leaves_alone(llmd_trial):
    sized = {"trainingServer": {"resources": {"requests": {"cpu": "1"}}}}
    extra = yaml.safe_dump({"router": {"latencyPredictor": sized}})
    predictor = _values({**TRIAL_ROUTER, "extra_values": extra}, _release(BOTH))["router"]["latencyPredictor"]
    assert predictor["trainingServer"]["resources"] == {"requests": {"cpu": "1"}}
    assert predictor["trainingServer"]["image"]["repository"] == "llm-d-latency-predictor-training-server"
    assert predictor["enabled"] is True


def test_with_the_feature_off_extra_values_set_its_keys_as_today(llmd_trial):
    router = llmd_features.default_router("aggregated", "router-v1")
    router["extra_values"] = "router:\n  latencyPredictor:\n    enabled: true\n"
    assert _values(router, _release(BOTH))["router"]["latencyPredictor"] == {"enabled": True}


def test_an_advanced_epp_config_keeps_the_features_values(llmd_trial):
    config = "apiVersion: llm-d.ai/v1\nkind: EndpointPickerConfig\nplugins: []\n"
    router = {**TRIAL_ROUTER, "advanced": {"feature_set": "router-v1", "epp_config": config}}
    values = _values(router, _release(BOTH))["router"]
    assert values["latencyPredictor"]["enabled"] is True
    assert values["latencyPredictor"]["trainingServer"]["image"]["tag"] == "v1.1.0"
    assert values["latencyPredictor"]["predictionServers"]["image"]["tag"] == "v1.1.0"
    assert values["epp"]["pluginsCustomConfig"] == {"epp-config.yaml": config}


def test_a_list_or_an_empty_mapping_is_one_value(monkeypatch):
    feature = _writes("shaped", {"router": {"epp": {"tolerations": [{"key": "a"}], "extraEnv": {}}}})
    name = _made_up(monkeypatch, feature)
    for extra, path in (
        ("router:\n  epp:\n    tolerations: []\n", "router.epp.tolerations"),
        ("router:\n  epp:\n    extraEnv:\n      X: '1'\n", "router.epp.extraEnv"),
    ):
        with pytest.raises(ValueError) as refused:
            _normalized(extra, name, {"shaped": {}})
        assert str(refused.value) == f"extra_values cannot set {path}; the feature shaped sets it"


def test_a_key_with_a_dot_in_it_is_one_key(monkeypatch):
    feature = _writes("dotted", {"router": {"epp": {"nodeSelector": {"kubernetes.io/arch": "arm64"}}}})
    name = _made_up(monkeypatch, feature)
    with pytest.raises(ValueError, match="the feature dotted sets it$"):
        _normalized("router:\n  epp:\n    nodeSelector:\n      kubernetes.io/arch: amd64\n", name, {"dotted": {}})
    other = _normalized("router:\n  epp:\n    nodeSelector:\n      kubernetes.io/os: linux\n", name, {"dotted": {}})
    assert other["extra_values"] is not None


def test_two_features_cannot_set_one_key_differently(monkeypatch):
    both_on = {"a": {}, "b": {}}
    name = _made_up(monkeypatch, _writes("a", {"router": {"x": 1}}), _writes("b", {"router": {"x": 2}}))
    with pytest.raises(ValueError) as refused:
        llmd_features.normalize_router({"features": both_on}, mode="aggregated", engine="vllm", feature_set=name)
    assert str(refused.value) == "a and b both set router.x"

    name = _made_up(monkeypatch, _writes("a", {"router": {"x": 1}}), _writes("b", {"router": {"x": {"y": 1}}}))
    with pytest.raises(ValueError) as refused:
        llmd_features.normalize_router({"features": both_on}, mode="aggregated", engine="vllm", feature_set=name)
    assert str(refused.value) == "a and b both set router.x.y"

    name = _made_up(monkeypatch, _writes("a", {"router": {"x": 1}}), _writes("b", {"router": {"x": 1, "z": 3}}))
    release = _release()
    release.feature_set = name
    assert {k: _values({"features": both_on}, release)["router"][k] for k in ("x", "z")} == {"x": 1, "z": 3}


@pytest.mark.parametrize(
    "written, owner",
    [
        ({"router": {"epp": {"image": {"tag": "mine"}}}}, "router.epp.image.tag; the portal owns it"),
        ({"router": {"modelServers": {"type": "x"}}}, "router.modelServers.type; the portal owns it"),
        ({"router": {"slot": {"image": {"tag": "mine"}}}}, "router.slot.image.tag; the portal owns it"),
        ({"router": {"slot": "x"}}, "router.slot; the portal owns it"),
        ({"router": {"epp": {"replicas": 3}}}, "router.epp.replicas; the recipe's router sizes own it"),
        (
            {"router": {"epp": {"resources": {"requests": {"cpu": "1"}}}}},
            "router.epp.resources.requests.cpu; the recipe's router sizes own it",
        ),
        ({"router": {"proxy": {"resources": {}}}}, "router.proxy.resources; the recipe's router sizes own it"),
    ],
)
def test_a_feature_cannot_set_what_others_own(monkeypatch, written, owner):
    slot = ImageSlot("slot", "x", "router.slot.image")
    name = _made_up(monkeypatch, _writes("bad", written), images={"slot": slot})
    with pytest.raises(ValueError) as refused:
        llmd_features.normalize_router({"features": {"bad": {}}}, mode="aggregated", engine="vllm", feature_set=name)
    assert str(refused.value) == f"bad cannot set {owner}"


def test_a_feature_may_change_a_value_of_the_skeleton(monkeypatch):
    name = _made_up(monkeypatch, _writes("mode", {"router": {"proxy": {"mode": "standalone"}}}))
    release = _release()
    release.feature_set = name
    proxy = _values({"features": {"mode": {}}}, release)["router"]["proxy"]
    assert proxy["mode"] == "standalone"
    assert proxy["enabled"] is True  # the rest of the skeleton stays


def test_chart_values_get_the_inputs_the_mode_the_engine_and_the_replicas(monkeypatch):
    def _seen(inputs, ctx):
        return {"router": {"seen": {
            "inputs": dict(inputs), "mode": ctx.mode, "engine": ctx.engine, "replicas": ctx.epp_replicas,
        }}}

    feature = Feature(
        key="look", label_key="x", modes=frozenset({"aggregated"}), fields=(InputField("depth", "int", 4),),
        chart_values=_seen,
    )
    release = _release()
    release.feature_set = _made_up(monkeypatch, feature)
    router = {"features": {"look": {"depth": 7}}, "epp": {"replicas": 2}}
    assert _values(router, release, engine="sglang")["router"]["seen"] == {
        "inputs": {"depth": 7}, "mode": "aggregated", "engine": "sglang", "replicas": 2,
    }


def test_the_values_a_feature_returns_are_not_written_to(monkeypatch):
    constant = {"router": {"slot": {"enabled": True}}}
    slot = ImageSlot("slot", "x", "router.slot.image")
    release = _release({"slot": TRAIN})
    release.feature_set = _made_up(monkeypatch, _writes("const", constant, images=("slot",)), images={"slot": slot})
    assert _values({"features": {"const": {}}}, release)["router"]["slot"]["image"]["tag"] == "v1.1.0"
    assert constant == {"router": {"slot": {"enabled": True}}}


# ── a release in use gets an image: what was measured before still counts ──────────────────


def _measured(release, tags):
    return SimpleNamespace(configurations=[{"llmd_release_id": str(release.id), "llmd_image_tags": tags}])


def _deployed(release, tags):
    return SimpleNamespace(llmd_release_id=release.id, llmd_image_tags=tags)


def test_filling_an_image_of_a_used_release_leaves_its_measurements_standing(llmd_trial):
    before, after = _release(), _release(BOTH)
    after.id = before.id
    old = llmd_releases.image_tags(before, None, pd=False)
    new = llmd_releases.image_tags(after, None, pd=False)
    assert set(new) - set(old) == {"latency_training", "latency_prediction"}

    # The deployment's tags were settled again after the fill, or the measurement is the newer one.
    assert deployment_capacity._release_change(_measured(before, old), _deployed(after, new)) is None
    assert deployment_capacity._release_change(_measured(after, new), _deployed(before, old)) is None


def test_another_tag_of_an_image_both_rows_name_is_a_change(llmd_trial):
    release = _release(BOTH)
    own = llmd_releases.image_tags(release, None, pd=False)
    change = {"measured": str(release.id), "current": str(release.id)}

    predictor = llmd_releases.image_tags(release, {"latency_training": "v1.1.1"}, pd=False)
    assert deployment_capacity._release_change(_measured(release, own), _deployed(release, predictor)) == change
    epp = llmd_releases.image_tags(release, {"epp": "v1.1.1"}, pd=False)
    assert deployment_capacity._release_change(_measured(release, own), _deployed(release, epp)) == change
    assert deployment_capacity._release_change(_measured(release, own), _deployed(release, dict(own))) is None


def test_the_releases_own_images_are_compared_as_before():
    release = _release()
    tags = llmd_releases.image_tags(release, None, pd=False)
    change = {"measured": str(release.id), "current": str(release.id)}

    # A row that names one of the three and a row that does not are still two sets of images.
    with_sidecar = {**tags, "sidecar": "v1.1.0"}
    assert deployment_capacity._release_change(_measured(release, tags), _deployed(release, with_sidecar)) == change
    # Without tags on a row the release's own are used.
    assert deployment_capacity._release_change(_measured(release, None), _deployed(release, with_sidecar)) is None
    assert deployment_capacity._release_change(_measured(release, tags), _deployed(release, None)) is None

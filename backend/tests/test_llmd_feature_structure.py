"""What a router feature can declare beyond EPP plugins: plugin names, a picker, a minimum chart
version, images and chart values. Tried with a feature that exists only here (tests/llmd_trial.py)."""

import pytest
import yaml

from app.services import llmd_features
from app.services.llmd_features.model import Feature, FeatureSet, RenderCtx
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

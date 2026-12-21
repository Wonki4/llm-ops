import copy

import yaml
from app.services import llmd_features
from app.services.llmd_manifests import pd_epp_config

AGG_V1 = """apiVersion: llm-d.ai/v1
kind: EndpointPickerConfig
plugins:
- type: queue-scorer
- type: kv-cache-utilization-scorer
- type: prefix-cache-scorer
schedulingProfiles:
- name: default
  plugins:
  - pluginRef: queue-scorer
    weight: 2
  - pluginRef: kv-cache-utilization-scorer
    weight: 2
  - pluginRef: prefix-cache-scorer
    weight: 3
"""


def _render(mode, fs, router=None, **kw):
    router = router or llmd_features.default_router(mode, fs)
    return llmd_features.render_epp_config(router, mode=mode, feature_set=fs, **kw)


def test_pd_default_equals_todays_template_on_v09():
    assert _render("pd", "router-v0.9") == pd_epp_config(peak_prefill_throughput=33821, prefix_tokens_to_match=131072)


def test_pd_default_on_v1_only_changes_api_version():
    expected = pd_epp_config(peak_prefill_throughput=33821, prefix_tokens_to_match=131072)
    assert _render("pd", "router-v1") == expected.replace("llm-d.ai/v1alpha1", "llm-d.ai/v1", 1)


def test_aggregated_default_matches_chart_default_plugins():
    assert _render("aggregated", "router-v1") == AGG_V1
    assert _render("aggregated", "router-v0.9") == AGG_V1.replace("llm-d.ai/v1", "llm-d.ai/v1alpha1", 1)


def test_no_hit_lru_adds_scorer_with_weight_2():
    router = llmd_features.default_router("aggregated", "router-v1")
    router["features"]["prefix_cache"]["no_hit_lru"] = True
    cfg = yaml.safe_load(_render("aggregated", "router-v1", router))
    assert {"type": "no-hit-lru-scorer"} in cfg["plugins"]
    assert {"pluginRef": "no-hit-lru-scorer", "weight": 2} in cfg["schedulingProfiles"][0]["plugins"]


def test_precise_with_affinity_points_everything_at_precise_producer():
    router = {"features": {
        "load_balance": {}, "prefix_affinity": {"peak_prefill_throughput": 15926}, "precise_prefix_cache": {"block_size": 64},
    }}
    router = llmd_features.normalize_router(router, mode="aggregated", engine="vllm", feature_set="router-v1")
    cfg = yaml.safe_load(_render("aggregated", "router-v1", router, served_model="qwen"))
    by_type = {p["type"]: p.get("parameters", {}) for p in cfg["plugins"]}
    assert "approx-prefix-cache-producer" not in by_type
    assert by_type["token-producer"] == {"modelName": "qwen", "vllm": {"endpointDiscovery": {"attemptTimeout": "2s"}}}
    assert by_type["precise-prefix-cache-producer"]["tokenProcessorConfig"] == {"blockSizeTokens": 64}
    assert by_type["precise-prefix-cache-producer"]["kvEventsConfig"] == {
        "engineType": "vllm", "topicFilter": "kv@", "discoverPods": True,
        "podDiscoveryConfig": {"socketPort": 5556, "replaySocketPort": 5559},
    }
    for t in ("inflight-load-producer", "prefix-cache-affinity-filter"):
        assert by_type[t]["prefixMatchInfoProducerName"] == "precise-prefix-cache-producer"
    assert cfg["dataLayer"] == {"sources": [
        {"pluginRef": "endpoint-notification-source", "extractors": [{"pluginRef": "precise-prefix-cache-producer"}]},
    ]}


def test_prefix_decider_and_decode_weight():
    router = llmd_features.default_router("pd", "router-v1")
    router["features"]["pd_disagg"].update(decider="prefix", non_cached_tokens=256, decode_weight=2)
    cfg = yaml.safe_load(_render("pd", "router-v1", router))
    types = [p["type"] for p in cfg["plugins"]]
    assert types[0] == "prefix-based-pd-decider" and "always-disagg-pd-decider" not in types
    assert cfg["plugins"][0]["parameters"] == {"nonCachedTokens": 256}
    decode = next(p for p in cfg["schedulingProfiles"] if p["name"] == "decode")
    assert {"pluginRef": "active-request-scorer", "weight": 2} in decode["plugins"]


def test_advanced_replaces_whole_config():
    router = llmd_features.default_router("aggregated", "router-v1")
    router["advanced"] = {"feature_set": "router-v1", "epp_config": "apiVersion: llm-d.ai/v1\nkind: EndpointPickerConfig\n"}
    assert _render("aggregated", "router-v1", router) == router["advanced"]["epp_config"]


ADVANCED_MODEL_NAME = (
    "apiVersion: llm-d.ai/v1\nkind: EndpointPickerConfig\nplugins:\n- type: token-producer\n"
    "  parameters:\n    modelName: {{model_name}}\n- type: queue-scorer\n"
    "  parameters:\n    note: '{{ model_name }} queue'\n"
)


def test_advanced_fills_the_served_model_name():
    router = llmd_features.default_router("aggregated", "router-v1")
    router["advanced"] = {"feature_set": "router-v1", "epp_config": ADVANCED_MODEL_NAME}
    cfg = yaml.safe_load(_render("aggregated", "router-v1", router, served_model="Qwen/Qwen3-8B"))
    assert cfg["plugins"][0]["parameters"]["modelName"] == "Qwen/Qwen3-8B"
    assert cfg["plugins"][1]["parameters"]["note"] == "Qwen/Qwen3-8B queue"
    assert router["advanced"]["epp_config"] == ADVANCED_MODEL_NAME


def test_advanced_keeps_the_placeholder_without_a_served_model():
    """Like the features path: the recipe preview has no served model yet."""
    router = llmd_features.default_router("pd", "router-v0.9")
    router["advanced"] = {"feature_set": "router-v0.9", "epp_config": ADVANCED_MODEL_NAME}
    assert _render("pd", "router-v0.9", router) == ADVANCED_MODEL_NAME


def test_render_does_not_mutate_router():
    router = llmd_features.default_router("pd", "router-v1")
    before = copy.deepcopy(router)
    _render("pd", "router-v1", router)
    assert router == before


def test_served_model_defaults_to_placeholder():
    router = {"features": {"prefix_cache": {}, "precise_prefix_cache": {}}}
    router = llmd_features.normalize_router(router, mode="aggregated", engine="vllm", feature_set="router-v1")
    cfg = yaml.safe_load(_render("aggregated", "router-v1", router))
    token = next(p for p in cfg["plugins"] if p["type"] == "token-producer")
    assert token["parameters"]["modelName"] == "{{model_name}}"
    scorer = next(p for p in cfg["plugins"] if p["type"] == "prefix-cache-scorer")
    assert scorer["parameters"] == {"prefixMatchInfoProducerName": "precise-prefix-cache-producer"}


def test_epp_config_file_names():
    assert llmd_features.render.EPP_CONFIG_FILE == {"pd": "pd-config.yaml", "aggregated": "epp-config.yaml"}


def test_aggregated_prefix_affinity_filter_then_token_load_scorer():
    router = {"features": {"prefix_affinity": {"peak_prefill_throughput": 15926}}}
    router = llmd_features.normalize_router(router, mode="aggregated", engine="vllm", feature_set="router-v1")
    cfg = yaml.safe_load(_render("aggregated", "router-v1", router))
    refs = [e["pluginRef"] for e in cfg["schedulingProfiles"][0]["plugins"]]
    assert refs == ["prefix-cache-affinity-filter", "token-load-scorer"]


def test_pd_without_prefix_affinity_has_no_token_load_scorer():
    router = llmd_features.normalize_router(
        {"features": {"pd_disagg": {}, "load_balance": {}}}, mode="pd", engine="vllm", feature_set="router-v1"
    )
    cfg = yaml.safe_load(_render("pd", "router-v1", router))
    assert "token-load-scorer" not in [p["type"] for p in cfg["plugins"]]
    prefill = next(p for p in cfg["schedulingProfiles"] if p["name"] == "prefill")
    assert [e["pluginRef"] for e in prefill["plugins"]] == [
        "prefill-filter", "queue-scorer", "kv-cache-utilization-scorer", "max-score-picker",
    ]

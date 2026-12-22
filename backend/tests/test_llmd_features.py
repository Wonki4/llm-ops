import dataclasses

import pytest

from app.services import llmd_features
from app.services.llmd_features.model import version_tuple


def test_feature_sets_are_registered():
    assert set(llmd_features.FEATURE_SETS) == {"router-v0.9", "router-v1"}
    assert "precise_prefix_cache" not in llmd_features.get("router-v0.9").features
    assert llmd_features.get("router-v1").api_version == "llm-d.ai/v1"


def test_get_unknown_feature_set():
    with pytest.raises(ValueError, match="Unknown llm-d feature set 'x'"):
        llmd_features.get("x")


def test_default_router_per_mode():
    agg = llmd_features.default_router("aggregated", "router-v1")
    assert agg["features"] == {
        "load_balance": {"queue_weight": 2, "kv_cache_weight": 2},
        "prefix_cache": {"weight": 3, "no_hit_lru": False, "no_hit_lru_weight": 2},
    }
    assert agg["epp"] == {"replicas": 1} and agg["advanced"] is None and agg["extra_values"] is None
    pd = llmd_features.default_router("pd", "router-v0.9")
    assert pd["features"]["prefix_affinity"] == {
        "peak_prefill_throughput": 33821, "max_prefix_tokens_to_match": 131072, "affinity_threshold": 0.8,
    }
    assert pd["features"]["pd_disagg"] == {"decider": "always", "non_cached_tokens": 0, "decode_weight": 1}


@pytest.mark.parametrize("router,mode,message", [
    ({"features": {"prefix_cache": {}, "prefix_affinity": {"peak_prefill_throughput": 1}}}, "aggregated", "prefix_affinity"),
    ({"features": {"precise_prefix_cache": {}}}, "aggregated", "requires"),
    ({"features": {"pd_disagg": {}}}, "aggregated", "pd_disagg"),
    ({"features": {"prefix_affinity": {"peak_prefill_throughput": 1}}}, "pd", "pd_disagg"),
    ({"features": {"prefix_affinity": {}}}, "aggregated", "peak_prefill_throughput"),
    ({"features": {"load_balance": {"queue_weight": "x"}}}, "aggregated", "queue_weight"),
    ({"features": {"nope": {}}}, "aggregated", "nope"),
    ({"features": {"prefix_affinity": {"peak_prefill_throughput": 1}}, "epp": {"replicas": 2}}, "aggregated", "replicas"),
    ({"features": {"pd_disagg": {"decider": "prefix"}, "load_balance": {}}}, "pd", "vLLM"),
    ({"features": {}, "bogus": 1}, "aggregated", "bogus"),
    ({"features": {}, "epp": {"bogus": 1}}, "aggregated", "bogus"),
    ({"features": {}, "proxy": {"bogus": 1}}, "aggregated", "bogus"),
    ({"features": {}, "extra_values": 5}, "aggregated", "extra_values"),
    ({"features": {"load_balance": {"queue_weight": True}}}, "aggregated", "queue_weight"),
    ({"features": {"prefix_affinity": {"peak_prefill_throughput": 1, "affinity_threshold": 2}}}, "aggregated", "affinity_threshold"),
])
def test_normalize_router_rejects(router, mode, message):
    engine = "sglang" if message == "vLLM" else "vllm"
    with pytest.raises(ValueError, match=message):
        llmd_features.normalize_router(router, mode=mode, engine=engine, feature_set="router-v1")


def test_normalize_router_fills_defaults_without_mutating():
    raw = {"features": {"load_balance": {"queue_weight": 5}}}
    out = llmd_features.normalize_router(raw, mode="aggregated", engine="vllm", feature_set="router-v1")
    assert out["features"]["load_balance"] == {"queue_weight": 5, "kv_cache_weight": 2}
    assert out["epp"] == {"replicas": 1} and out["proxy"] == {}
    assert raw == {"features": {"load_balance": {"queue_weight": 5}}}
    none_out = llmd_features.normalize_router(None, mode="pd", engine="vllm", feature_set="router-v1")
    assert none_out == llmd_features.default_router("pd", "router-v1")


def test_advanced_needs_known_feature_set_and_mapping():
    base = llmd_features.default_router("aggregated", "router-v1")
    with pytest.raises(ValueError, match="feature set"):
        llmd_features.normalize_router({**base, "advanced": {"feature_set": "x", "epp_config": "kind: EndpointPickerConfig"}},
                                       mode="aggregated", engine="vllm", feature_set="router-v1")
    with pytest.raises(ValueError, match="EndpointPickerConfig"):
        llmd_features.normalize_router({**base, "advanced": {"feature_set": "router-v1", "epp_config": "- a"}},
                                       mode="aggregated", engine="vllm", feature_set="router-v1")


MODEL_NAME_CONFIG = (
    "apiVersion: llm-d.ai/v1\nkind: EndpointPickerConfig\nplugins:\n- type: token-producer\n"
    "  parameters:\n    modelName: {{model_name}}\n"
)


@pytest.mark.parametrize("placeholder", ["{{model_name}}", "{{ model_name }}", '"{{model_name}}"'])
def test_advanced_config_may_name_the_model_with_a_placeholder(placeholder):
    """The placeholder is filled at render; unquoted it is not YAML until then."""
    text = MODEL_NAME_CONFIG.replace("{{model_name}}", placeholder)
    base = llmd_features.default_router("aggregated", "router-v1")
    router = {**base, "advanced": {"feature_set": "router-v1", "epp_config": text}}
    out = llmd_features.normalize_router(router, mode="aggregated", engine="vllm", feature_set="router-v1")
    assert out["advanced"] == {"feature_set": "router-v1", "epp_config": text}


def test_check_release():
    router = llmd_features.default_router("aggregated", "router-v1")
    llmd_features.check_release(router, mode="aggregated", feature_set="router-v1", chart_version="v1.0.0")
    precise = {**router, "features": {**router["features"], "precise_prefix_cache": {"block_size": 64}}}
    with pytest.raises(ValueError, match="precise_prefix_cache"):
        llmd_features.check_release(precise, mode="aggregated", feature_set="router-v0.9", chart_version="v0.9.0")
    advanced = {**router, "advanced": {"feature_set": "router-v0.9", "epp_config": "kind: EndpointPickerConfig"}}
    with pytest.raises(ValueError, match="router-v0.9"):
        llmd_features.check_release(advanced, mode="aggregated", feature_set="router-v1", chart_version="v1.1.0")


def test_min_chart_version(monkeypatch):
    # The first feature list has no field with a minimum version, so patch one in.
    fs = llmd_features.get("router-v1")
    lb = fs.features["load_balance"]
    field = dataclasses.replace(lb.fields[0], min_chart_version="v1.1.0")
    patched = dataclasses.replace(fs, features={**fs.features, "load_balance": dataclasses.replace(lb, fields=(field, *lb.fields[1:]))})
    monkeypatch.setitem(llmd_features.FEATURE_SETS, "router-v1", patched)
    router = llmd_features.default_router("aggregated", "router-v1")
    with pytest.raises(ValueError, match="v1.1.0"):
        llmd_features.check_release(router, mode="aggregated", feature_set="router-v1", chart_version="v1.0.0")
    llmd_features.check_release(router, mode="aggregated", feature_set="router-v1", chart_version="v1.1.0")


def test_min_chart_version_skipped_when_value_omitted(monkeypatch):
    fs = llmd_features.get("router-v1")
    lb = fs.features["load_balance"]
    field = dataclasses.replace(lb.fields[0], min_chart_version="v1.1.0")
    patched = dataclasses.replace(fs, features={**fs.features, "load_balance": dataclasses.replace(lb, fields=(field, *lb.fields[1:]))})
    monkeypatch.setitem(llmd_features.FEATURE_SETS, "router-v1", patched)
    router = llmd_features.default_router("aggregated", "router-v1")
    router["features"]["load_balance"]["queue_weight"] = 1  # equals omit_when
    llmd_features.check_release(router, mode="aggregated", feature_set="router-v1", chart_version="v1.0.0")


def test_version_tuple():
    assert version_tuple("v1.1.0") == (1, 1, 0) and version_tuple("1.0.0-mirror") == (1, 0, 0)
    with pytest.raises(ValueError):
        version_tuple("main")


def test_feature_sets_payload_shape():
    payload = llmd_features.feature_sets_payload()
    by_name = {p["name"]: p for p in payload}
    v1 = by_name["router-v1"]
    assert v1["api_version"] == "llm-d.ai/v1"
    assert v1["default_sidecar_args"] == ["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=1", "--secure-serving=false"]
    assert v1["mode_defaults"]["pd"]["prefix_affinity"] == {"peak_prefill_throughput": 33821}
    feats = {f["key"]: f for f in v1["features"]}
    assert feats["pd_disagg"]["mandatory_in"] == ["pd"]
    assert feats["prefix_cache"]["modes"] == ["aggregated", "pd"]
    assert feats["prefix_affinity"]["single_epp"] is True
    field = feats["prefix_affinity"]["fields"][0]
    assert field["name"] == "peak_prefill_throughput" and field["required"] is True and field["minimum"] == 1
    assert "precise_prefix_cache" not in {f["key"] for f in by_name["router-v0.9"]["features"]}

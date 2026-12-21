"""The ``router-v0.9`` feature set, plus the feature definitions both sets share."""

from __future__ import annotations

from .model import Feature, FeatureSet, InputField

_BOTH = frozenset({"aggregated", "pd"})

COMMON_FEATURES: dict[str, Feature] = {
    "load_balance": Feature(
        key="load_balance",
        label_key="llmd.feature.loadBalance",
        modes=_BOTH,
        fields=(
            InputField("queue_weight", "int", 2, minimum=0, omit_when=1),
            InputField("kv_cache_weight", "int", 2, minimum=0, omit_when=1),
        ),
    ),
    "prefix_cache": Feature(
        key="prefix_cache",
        label_key="llmd.feature.prefixCache",
        modes=_BOTH,
        fields=(
            InputField("weight", "int", 3, minimum=0, omit_when=1),
            InputField("no_hit_lru", "bool", False),
            InputField("no_hit_lru_weight", "int", 2, minimum=0, omit_when=1),
        ),
        conflicts=("prefix_affinity",),
    ),
    "prefix_affinity": Feature(
        key="prefix_affinity",
        label_key="llmd.feature.prefixAffinity",
        modes=_BOTH,
        fields=(
            InputField("peak_prefill_throughput", "int", None, minimum=1, required=True),
            InputField("max_prefix_tokens_to_match", "int", 131072, minimum=1),
            InputField("affinity_threshold", "float", 0.8, minimum=0, maximum=1, omit_when=0.8),
        ),
        conflicts=("prefix_cache",),
        single_epp=True,
    ),
    "pd_disagg": Feature(
        key="pd_disagg",
        label_key="llmd.feature.pdDisagg",
        modes=frozenset({"pd"}),
        fields=(
            InputField("decider", "choice", "always", choices=("always", "prefix")),
            InputField("non_cached_tokens", "int", 0, minimum=0, omit_when=0),
            InputField("decode_weight", "int", 1, minimum=0, omit_when=1),
        ),
        single_epp=True,
        mandatory_in=frozenset({"pd"}),
    ),
}

MODE_DEFAULTS: dict[str, dict[str, dict]] = {
    "aggregated": {"load_balance": {}, "prefix_cache": {}},
    "pd": {"pd_disagg": {}, "prefix_affinity": {"peak_prefill_throughput": 33821}},
}

ROUTER_V09 = FeatureSet(
    name="router-v0.9",
    api_version="llm-d.ai/v1alpha1",
    features=dict(COMMON_FEATURES),
    default_sidecar_args=(
        "--port=8000",
        "--vllm-port=8200",
        "--kv-connector=nixlv2",
        "--zap-log-level=1",
        "--secure-proxy=false",
    ),
    mode_defaults=MODE_DEFAULTS,
    ha_mode=False,
)

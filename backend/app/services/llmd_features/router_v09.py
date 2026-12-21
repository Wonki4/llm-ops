"""The ``router-v0.9`` feature set, plus the feature definitions both sets share."""

from __future__ import annotations

from dataclasses import replace

from .model import Feature, FeatureSet, InputField, RenderCtx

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

def _rendered(feature: Feature, name: str, values: dict):
    """The input's value, or None when it equals its ``omit_when`` (left out)."""
    spec = next(f for f in feature.fields if f.name == name)
    value = values.get(name, spec.default)
    return value if spec.is_rendered(value) else None


def _contribute_load_balance(values: dict, ctx: RenderCtx) -> None:
    feature = COMMON_FEATURES["load_balance"]
    ctx.add_plugin(RenderCtx.SCORER, "queue-scorer")
    ctx.add_plugin(RenderCtx.SCORER, "kv-cache-utilization-scorer")
    ctx.add_entry(ctx.main_profile, RenderCtx.SCORER, "queue-scorer", _rendered(feature, "queue_weight", values))
    ctx.add_entry(
        ctx.main_profile, RenderCtx.SCORER, "kv-cache-utilization-scorer", _rendered(feature, "kv_cache_weight", values)
    )


def _contribute_prefix_cache(values: dict, ctx: RenderCtx) -> None:
    feature = COMMON_FEATURES["prefix_cache"]
    params = ctx.prefix_producer_params
    ctx.add_plugin(RenderCtx.SCORER, "prefix-cache-scorer", params)
    ctx.add_entry(ctx.main_profile, RenderCtx.SCORER, "prefix-cache-scorer", _rendered(feature, "weight", values))
    if values.get("no_hit_lru"):
        ctx.add_plugin(RenderCtx.SCORER, "no-hit-lru-scorer", params)
        ctx.add_entry(
            ctx.main_profile, RenderCtx.SCORER, "no-hit-lru-scorer", _rendered(feature, "no_hit_lru_weight", values)
        )


def _contribute_prefix_affinity(values: dict, ctx: RenderCtx) -> None:
    feature = COMMON_FEATURES["prefix_affinity"]
    params = ctx.prefix_producer_params
    if not ctx.precise:
        ctx.add_plugin(
            RenderCtx.PRODUCER_LOAD,
            "approx-prefix-cache-producer",
            {"maxPrefixTokensToMatch": values["max_prefix_tokens_to_match"]},
        )
    ctx.add_plugin(RenderCtx.PRODUCER_LOAD, "inflight-load-producer", params)
    filter_params = {"peakPrefillThroughput": values["peak_prefill_throughput"]}
    threshold = _rendered(feature, "affinity_threshold", values)
    if threshold is not None:
        filter_params["affinityThreshold"] = threshold
    ctx.add_plugin(RenderCtx.FILTER, "prefix-cache-affinity-filter", {**filter_params, **params})
    ctx.add_entry(ctx.main_profile, RenderCtx.FILTER, "prefix-cache-affinity-filter")
    ctx.add_plugin(RenderCtx.SCORER, "token-load-scorer")
    ctx.add_entry(ctx.main_profile, RenderCtx.SCORER, "token-load-scorer")


def _contribute_pd_disagg(values: dict, ctx: RenderCtx) -> None:
    feature = COMMON_FEATURES["pd_disagg"]
    if values.get("decider", "always") == "prefix":
        decider = "prefix-based-pd-decider"
        tokens = _rendered(feature, "non_cached_tokens", values)
        decider_params = {"nonCachedTokens": tokens} if tokens is not None else None
    else:
        decider = "always-disagg-pd-decider"
        decider_params = None
    ctx.add_plugin(RenderCtx.DECIDER, decider, decider_params)
    ctx.add_plugin(RenderCtx.HANDLER, "disagg-profile-handler", {"deciders": {"prefill": decider}})
    ctx.add_plugin(RenderCtx.PREFILL_FILTER, "prefill-filter")
    ctx.add_plugin(RenderCtx.DECODE_FILTER, "decode-filter")
    ctx.add_plugin(RenderCtx.SCORER, "active-request-scorer")
    ctx.add_entry("prefill", RenderCtx.PREFILL_FILTER, "prefill-filter")
    ctx.add_entry("decode", RenderCtx.DECODE_FILTER, "decode-filter")
    ctx.add_entry("decode", RenderCtx.SCORER, "active-request-scorer", _rendered(feature, "decode_weight", values))


_CONTRIBUTIONS = {
    "load_balance": _contribute_load_balance,
    "prefix_cache": _contribute_prefix_cache,
    "prefix_affinity": _contribute_prefix_affinity,
    "pd_disagg": _contribute_pd_disagg,
}
COMMON_FEATURES = {
    key: replace(feature, contribute=_CONTRIBUTIONS[key]) for key, feature in COMMON_FEATURES.items()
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

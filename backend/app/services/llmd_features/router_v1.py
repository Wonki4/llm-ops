"""The ``router-v1`` feature set: the shared features plus precise prefix cache."""

from __future__ import annotations

from .model import Feature, FeatureSet, InputField, RenderCtx
from .router_v09 import COMMON_FEATURES, MODE_DEFAULTS

def _contribute_precise_prefix_cache(values: dict, ctx: RenderCtx) -> None:
    ctx.add_plugin(
        RenderCtx.PRODUCER,
        "token-producer",
        {"modelName": ctx.served_model, "vllm": {"endpointDiscovery": {"attemptTimeout": "2s"}}},
    )
    ctx.add_plugin(RenderCtx.PRODUCER, "endpoint-notification-source")
    ctx.add_plugin(
        RenderCtx.PRODUCER,
        "precise-prefix-cache-producer",
        {
            "tokenProcessorConfig": {"blockSizeTokens": values["block_size"]},
            "kvEventsConfig": {
                "engineType": "vllm",
                "topicFilter": "kv@",
                "discoverPods": True,
                "podDiscoveryConfig": {"socketPort": 5556, "replaySocketPort": 5559},
            },
        },
    )
    ctx.data_layer = {
        "sources": [
            {
                "pluginRef": "endpoint-notification-source",
                "extractors": [{"pluginRef": "precise-prefix-cache-producer"}],
            }
        ]
    }


PRECISE_PREFIX_CACHE = Feature(
    key="precise_prefix_cache",
    label_key="llmd.feature.precisePrefixCache",
    modes=frozenset({"aggregated"}),
    fields=(InputField("block_size", "int", 64, minimum=1),),
    requires_any=("prefix_cache", "prefix_affinity"),
    serving_change=True,
    contribute=_contribute_precise_prefix_cache,
)

ROUTER_V1 = FeatureSet(
    name="router-v1",
    api_version="llm-d.ai/v1",
    features={**COMMON_FEATURES, PRECISE_PREFIX_CACHE.key: PRECISE_PREFIX_CACHE},
    default_sidecar_args=(
        "--port=8000",
        "--kv-connector=nixlv2",
        "--zap-log-level=1",
        "--secure-serving=false",
    ),
    mode_defaults=MODE_DEFAULTS,
    ha_mode=True,
)

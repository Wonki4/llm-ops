"""A router feature that exists only in the tests.

No real feature uses the wider structure yet (chart values, images, a minimum chart version,
named plugins, a picker). This one writes what chart v1.1.0 writes by itself when
``router.latencyPredictor.enabled`` is on, so the structure can be tried against the real chart
and the real EPP. The real feature comes with its own inputs and screens.
"""

import dataclasses

from app.services.llmd_features.model import Feature, FeatureSet, ImageSlot, RenderCtx
from app.services.llmd_features.router_v1 import ROUTER_V1

TRAINING = ImageSlot("latency_training", "llmd.image.latencyTraining", "router.latencyPredictor.trainingServer.image")
PREDICTION = ImageSlot(
    "latency_prediction", "llmd.image.latencyPrediction", "router.latencyPredictor.predictionServers.image"
)

_AFFINITY = {"ttftSource": "latencyPredictor", "maxTTFTPenaltyMs": 5000}


def _contribute(values: dict, ctx: RenderCtx) -> None:
    profile = ctx.main_profile
    ctx.add_plugin(RenderCtx.PRODUCER, "predicted-latency-producer")
    ctx.add_plugin(
        RenderCtx.FILTER,
        "prefix-cache-affinity-filter",
        {"affinityThreshold": 0.99, **_AFFINITY},
        name="strict-affinity-filter",
    )
    ctx.add_entry(profile, RenderCtx.FILTER, "strict-affinity-filter")
    ctx.add_plugin(RenderCtx.FILTER, "slo-headroom-tier-filter")
    ctx.add_entry(profile, RenderCtx.FILTER, "slo-headroom-tier-filter")
    ctx.add_plugin(
        RenderCtx.FILTER,
        "prefix-cache-affinity-filter",
        {"affinityThreshold": 0.8, **_AFFINITY},
        name="loose-affinity-filter",
    )
    ctx.add_entry(profile, RenderCtx.FILTER, "loose-affinity-filter")
    ctx.add_plugin(RenderCtx.SCORER, "latency-scorer")
    ctx.add_entry(profile, RenderCtx.SCORER, "latency-scorer")
    ctx.add_plugin(RenderCtx.SCORER, "latency-slo-admitter")
    ctx.set_picker("weighted-random-picker")


TRIAL = Feature(
    key="predicted_latency",
    label_key="llmd.feature.predictedLatency",
    modes=frozenset({"aggregated"}),
    fields=(),
    conflicts=("load_balance", "prefix_cache", "prefix_affinity"),
    min_chart_version="v1.1.0",
    images=("latency_training", "latency_prediction"),
    contribute=_contribute,
    chart_values=lambda inputs, ctx: {"router": {"latencyPredictor": {"enabled": True}}},
)


def trial_set() -> FeatureSet:
    """``router-v1`` with the trial feature and its two image slots, under the same name."""
    return dataclasses.replace(
        ROUTER_V1,
        features={**ROUTER_V1.features, TRIAL.key: TRIAL},
        images={TRAINING.key: TRAINING, PREDICTION.key: PREDICTION},
    )

"""Render an llm-d ``EndpointPickerConfig`` from a normalized recipe router."""

from __future__ import annotations

from .model import RenderCtx

EPP_CONFIG_FILE: dict[str, str] = {"pd": "pd-config.yaml", "aggregated": "epp-config.yaml"}

_MODEL_PLACEHOLDER = "{{model_name}}"


def render_epp_config(router: dict, *, mode: str, feature_set: str, served_model: str | None = None) -> str:
    """The EPP config text for ``router`` (as ``normalize_router`` returns it).

    An ``advanced`` override is returned as written. The router dict is not modified.
    """
    from . import get  # package init imports this module

    advanced = router.get("advanced")
    if advanced:
        return advanced["epp_config"]

    fs = get(feature_set)
    features = router.get("features") or {}
    ctx = RenderCtx(mode, served_model or _MODEL_PLACEHOLDER)
    ctx.precise = "precise_prefix_cache" in fs.features and "precise_prefix_cache" in features
    for key, feature in fs.features.items():
        if key in features and feature.contribute is not None:
            feature.contribute(features[key], ctx)

    if mode == "pd":
        ctx.add_plugin(RenderCtx.PICKER, "max-score-picker")
        for name in ctx.profiles:
            ctx.add_entry(name, RenderCtx.PICKER, "max-score-picker")

    config: dict = {
        "apiVersion": fs.api_version,
        "kind": "EndpointPickerConfig",
        "plugins": [plugin for _, plugin in sorted(ctx.plugins, key=lambda item: item[0])],
    }
    if ctx.data_layer:
        config["dataLayer"] = ctx.data_layer
    config["schedulingProfiles"] = [
        {"name": name, "plugins": [entry for _, entry in sorted(entries, key=lambda item: item[0])]}
        for name, entries in ctx.profiles.items()
    ]

    from app.services.pd_router import dump_values  # lazy: keeps this package import-light

    return dump_values(config)

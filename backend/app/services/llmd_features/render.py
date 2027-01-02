"""Render an llm-d ``EndpointPickerConfig`` from a normalized recipe router."""

from __future__ import annotations

from .model import RenderCtx

EPP_CONFIG_FILE: dict[str, str] = {"pd": "pd-config.yaml", "aggregated": "epp-config.yaml"}

_MODEL_PLACEHOLDER = "{{model_name}}"


def fill_model_name(text: str, name: str) -> str:
    """``text`` with each ``{{model_name}}`` (spaces inside allowed) replaced by ``name``."""
    from app.services.pd_serving import fill_model_name as fill  # lazy: keeps this package import-light

    return fill(text, name)


def render_epp_config(router: dict, *, mode: str, feature_set: str, served_model: str | None = None) -> str:
    """The EPP config text for ``router`` (as ``normalize_router`` returns it).

    An ``advanced`` override is returned as written, with ``{{model_name}}`` filled with
    ``served_model`` when there is one (without one it stays, as on the features path). The
    router dict is not modified.
    """
    from . import get  # package init imports this module

    advanced = router.get("advanced")
    if advanced:
        text = advanced["epp_config"]
        return fill_model_name(text, served_model) if served_model else text

    fs = get(feature_set)
    features = router.get("features") or {}
    ctx = RenderCtx(mode, served_model or _MODEL_PLACEHOLDER)
    ctx.precise = "precise_prefix_cache" in fs.features and "precise_prefix_cache" in features
    for key, feature in fs.features.items():
        if key in features and feature.contribute is not None:
            feature.contribute(features[key], ctx)

    # The picker ends every profile: the one a feature set, else the mode's own (none when aggregated).
    picker = ctx.picker or (("max-score-picker", None) if mode == "pd" else None)
    if picker:
        picker_type, picker_parameters = picker
        ctx.add_plugin(RenderCtx.PICKER, picker_type, picker_parameters)
        for name in ctx.profiles:
            ctx.add_entry(name, RenderCtx.PICKER, picker_type)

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

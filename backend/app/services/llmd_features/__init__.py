"""Code-defined llm-d router feature sets and recipe ``router`` checks.

Pure Python, no I/O and no DB. Router dict shape::

    {"features": {<key>: {<field>: value}}, "epp": {...}, "proxy": {...},
     "extra_values": str | None,
     "advanced": None | {"feature_set": str, "epp_config": str}}
"""

from __future__ import annotations

import copy
from collections.abc import Collection
from typing import Any

import yaml

from .model import Feature, FeatureSet, ImageSlot, InputField, ValuesCtx, version_tuple
from .router_v09 import ROUTER_V09
from . import render
from .render import render_epp_config
from .router_v1 import ROUTER_V1
from .serving import apply_serving_requirements
from .values import feature_values, owned_by_features

__all__ = [
    "FEATURE_SETS",
    "Feature",
    "FeatureSet",
    "ImageSlot",
    "InputField",
    "ValuesCtx",
    "apply_serving_requirements",
    "check_release",
    "default_router",
    "feature_sets_payload",
    "feature_values",
    "get",
    "normalize_router",
    "owned_by_features",
    "render",
    "require_images",
    "render_epp_config",
    "version_tuple",
]

FEATURE_SETS: dict[str, FeatureSet] = {
    ROUTER_V09.name: ROUTER_V09,
    ROUTER_V1.name: ROUTER_V1,
}

_TOP_KEYS = ("features", "epp", "proxy", "extra_values", "advanced")
_EPP_KEYS = ("replicas", "resources")
_PROXY_KEYS = ("resources",)
_ADVANCED_KEYS = ("feature_set", "epp_config")


def get(name: str) -> FeatureSet:
    if not isinstance(name, str) or name not in FEATURE_SETS:
        raise ValueError(f"Unknown llm-d feature set {name!r}")
    return FEATURE_SETS[name]


def _feature_defaults(feature: Feature) -> dict[str, Any]:
    return {f.name: f.default for f in feature.fields if f.default is not None}


def default_router(mode: str, feature_set: str) -> dict:
    fs = get(feature_set)
    features: dict[str, dict] = {}
    for key, overrides in fs.mode_defaults.get(mode, {}).items():
        feature = fs.features[key]
        features[key] = {**_feature_defaults(feature), **overrides}
    return {
        "features": features,
        "epp": {"replicas": 1},
        "proxy": {},
        "extra_values": None,
        "advanced": None,
    }


def _check_unknown_keys(where: str, value: dict, allowed: tuple[str, ...]) -> None:
    for key in value:
        if key not in allowed:
            raise ValueError(f"Unknown {where} key '{key}'")


def _coerce_field(feature_key: str, spec: InputField, value: Any) -> Any:
    label = f"{feature_key}.{spec.name}"
    if spec.kind == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"{label}: must be true or false")
        return value
    if spec.kind == "choice":
        if value not in spec.choices:
            raise ValueError(f"{label}: must be one of {', '.join(spec.choices)}")
        return value
    if isinstance(value, bool):
        raise ValueError(f"{label}: must be a number")
    if spec.kind == "int":
        if not isinstance(value, int):
            raise ValueError(f"{label}: must be an integer")
    elif not isinstance(value, (int, float)):
        raise ValueError(f"{label}: must be a number")
    else:
        value = float(value)
    if spec.minimum is not None and value < spec.minimum:
        raise ValueError(f"{label}: must be at least {spec.minimum:g}")
    if spec.maximum is not None and value > spec.maximum:
        raise ValueError(f"{label}: must be at most {spec.maximum:g}")
    return value


def _normalize_feature(feature: Feature, raw: Any) -> dict[str, Any]:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError(f"{feature.key}: must be a mapping of input values")
    known = {f.name for f in feature.fields}
    for name in raw:
        if name not in known:
            raise ValueError(f"{feature.key}.{name}: unknown input")
    out: dict[str, Any] = {}
    for spec in feature.fields:
        if spec.name in raw and raw[spec.name] is not None:
            out[spec.name] = _coerce_field(feature.key, spec, raw[spec.name])
        elif spec.required and spec.default is None:
            raise ValueError(f"{feature.key}.{spec.name}: required")
        else:
            out[spec.name] = spec.default
    return out


def _normalize_mapping_section(where: str, raw: Any, allowed: tuple[str, ...]) -> dict:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError(f"{where} must be a mapping")
    _check_unknown_keys(where, raw, allowed)
    out = copy.deepcopy(raw)
    if "resources" in out and not isinstance(out["resources"], dict):
        raise ValueError(f"{where}.resources must be a mapping")
    return out


def _check_advanced(advanced: Any) -> dict | None:
    if advanced is None:
        return None
    if not isinstance(advanced, dict):
        raise ValueError("advanced must be a mapping with feature_set and epp_config")
    _check_unknown_keys("advanced", advanced, _ADVANCED_KEYS)
    get(advanced.get("feature_set"))  # unknown feature set -> ValueError
    text = advanced.get("epp_config")
    try:
        # {{model_name}} is filled at render (render_epp_config); unquoted it is YAML only then.
        parsed = yaml.safe_load(render.fill_model_name(text, "model")) if isinstance(text, str) else None
    except yaml.YAMLError:
        parsed = None
    if not isinstance(parsed, dict) or parsed.get("kind") != "EndpointPickerConfig":
        raise ValueError("advanced.epp_config must be a YAML mapping of kind EndpointPickerConfig")
    return {"feature_set": advanced["feature_set"], "epp_config": text}


def normalize_router(router: dict | None, *, mode: str, engine: str, feature_set: str) -> dict:
    """Validate a recipe ``router`` dict and return a new, defaults-filled copy."""
    if router is None:
        return default_router(mode, feature_set)
    if not isinstance(router, dict):
        raise ValueError("router must be a mapping")
    fs = get(feature_set)
    _check_unknown_keys("router", router, _TOP_KEYS)

    raw_features = router.get("features") or {}
    if not isinstance(raw_features, dict):
        raise ValueError("router.features must be a mapping")
    for key in raw_features:
        if key not in fs.features:
            raise ValueError(f"Unknown router feature '{key}' in feature set '{fs.name}'")
    for key in raw_features:
        if mode not in fs.features[key].modes:
            raise ValueError(f"{key} is not available in {mode} mode")
    for key, feature in fs.features.items():
        if mode in feature.mandatory_in and key not in raw_features:
            raise ValueError(f"{key} is required in {mode} mode")
    for key in raw_features:
        for other in fs.features[key].conflicts:
            if other in raw_features:
                raise ValueError(f"{key} cannot be combined with {other}")
    for key in raw_features:
        needs = fs.features[key].requires_any
        if needs and not any(n in raw_features for n in needs):
            raise ValueError(f"{key} requires one of {', '.join(needs)}")

    features = {key: _normalize_feature(fs.features[key], raw) for key, raw in raw_features.items()}

    if features.get("pd_disagg", {}).get("decider") == "prefix" and engine != "vllm":
        raise ValueError("pd_disagg decider 'prefix' needs vLLM")

    epp = _normalize_mapping_section("epp", router.get("epp"), _EPP_KEYS)
    replicas = epp.get("replicas", 1)
    if isinstance(replicas, bool) or not isinstance(replicas, int) or replicas < 1:
        raise ValueError("epp.replicas must be an integer of at least 1")
    epp["replicas"] = replicas
    for key in features:
        if fs.features[key].single_epp and replicas != 1:
            raise ValueError(f"{key} needs epp.replicas 1")

    proxy = _normalize_mapping_section("proxy", router.get("proxy"), _PROXY_KEYS)

    # Also without extra values: two features that write one key differently show here, at save.
    feature_paths = owned_by_features(
        {"features": features, "epp": epp}, mode=mode, engine=engine, feature_set=fs.name
    )

    extra_values = router.get("extra_values")
    if extra_values is not None and not isinstance(extra_values, str):
        raise ValueError("extra_values must be a string")
    if extra_values is not None and not extra_values.strip():
        extra_values = None
    if extra_values is not None:
        from app.services import llmd_render  # llmd_render imports this package

        llmd_render.check_extra_values(llmd_render.parse_extra_values(extra_values), feature_paths)

    return {
        "features": features,
        "epp": epp,
        "proxy": proxy,
        "extra_values": extra_values,
        "advanced": _check_advanced(router.get("advanced")),
    }


def require_images(feature: Feature, release_images: Collection[str]) -> None:
    """ValueError naming the first image ``feature`` needs that is not among ``release_images``."""
    for slot in feature.images:
        if slot not in release_images:
            raise ValueError(f"{feature.key} needs the image '{slot}', which the release does not have")


def check_release(
    router: dict, *, mode: str, feature_set: str, chart_version: str, release_images: Collection[str] = ()
) -> None:
    """Deploy-time compatibility check of a router against a registered release.

    ``release_images`` are the slots of the release's extra images (``llmd_releases.extra_images``).
    """
    fs = get(feature_set)
    features = router.get("features") or {}
    for key, values in features.items():
        feature = fs.features.get(key)
        if feature is None:
            raise ValueError(f"Unknown router feature '{key}' in feature set '{fs.name}'")
        if mode not in feature.modes:
            raise ValueError(f"{key} is not available in {mode} mode")
        if feature.min_chart_version and version_tuple(chart_version) < version_tuple(feature.min_chart_version):
            raise ValueError(
                f"{key} needs chart version {feature.min_chart_version} or newer (release is {chart_version})"
            )
        require_images(feature, release_images)
        for spec in feature.fields:
            if spec.min_chart_version is None:
                continue
            value = (values or {}).get(spec.name, spec.default)
            if not spec.is_rendered(value):
                continue
            if version_tuple(chart_version) < version_tuple(spec.min_chart_version):
                raise ValueError(
                    f"{key}.{spec.name} needs chart version {spec.min_chart_version} or newer "
                    f"(release is {chart_version})"
                )
    advanced = router.get("advanced")
    if advanced and advanced.get("feature_set") != fs.name:
        raise ValueError(
            f"advanced EPP config was written for feature set '{advanced.get('feature_set')}', "
            f"but the release uses '{fs.name}'"
        )


def feature_sets_payload() -> list[dict]:
    """Serializable catalog of every feature set, for the API and the UI."""
    payload = []
    for fs in FEATURE_SETS.values():
        features = []
        for feature in fs.features.values():
            features.append({
                "key": feature.key,
                "label_key": feature.label_key,
                "modes": sorted(feature.modes),
                "fields": [
                    {
                        "name": f.name,
                        "kind": f.kind,
                        "default": f.default,
                        "minimum": f.minimum,
                        "maximum": f.maximum,
                        "choices": list(f.choices),
                        "required": f.required,
                        "min_chart_version": f.min_chart_version,
                    }
                    for f in feature.fields
                ],
                "requires_any": list(feature.requires_any),
                "conflicts": list(feature.conflicts),
                "single_epp": feature.single_epp,
                "serving_change": feature.serving_change,
                "mandatory_in": sorted(feature.mandatory_in),
                "min_chart_version": feature.min_chart_version,
                "images": list(feature.images),
            })
        payload.append({
            "name": fs.name,
            "api_version": fs.api_version,
            "default_sidecar_args": list(fs.default_sidecar_args),
            "mode_defaults": copy.deepcopy(fs.mode_defaults),
            "features": features,
            "images": [{"key": slot.key, "label_key": slot.label_key} for slot in fs.images.values()],
        })
    return payload

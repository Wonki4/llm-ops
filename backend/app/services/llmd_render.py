"""Render the llm-d router Helm values from a release, the recipe's router and its extra values.

Order (spec): bundle skeleton, recipe epp/proxy sizing, EPP config, release images, what the
switched-on features add (their chart values and the images they need), the user's extra
values, then the portal-owned keys last so nothing can beat them.
"""

import copy
from collections.abc import Mapping, Sequence

import yaml

from app.services import llmd_features, llmd_releases
from app.services.llmd_features.render import EPP_CONFIG_FILE
from app.services.llmd_manifests import deep_merge, default_llmd_values
from app.services.model_deployment_manifests import LABEL_LLMD_MODEL
from app.services.pd_serving import parse_router_values
from app.services.serving_names import model_label

# Keys the portal sets itself. The recipe's extra values may not touch them.
OWNED_PATHS: tuple[str, ...] = (
    "router.modelServers.matchLabels",
    "router.modelServers.targetPorts",
    "router.modelServers.type",
    "router.inferencePool.create",
    "router.epp.image",
    "router.proxy.image",
    "router.proxy.presets.envoy.image",
    "router.proxy.configMap.name",
    "router.epp.flags.endpoint-selector",
    "router.epp.flags.endpoint-target-ports",
    "router.epp.flags.pool-name",
    "router.epp.flags.pool-namespace",
    "router.epp.pluginsConfigFile",
    "router.epp.pluginsCustomConfig",
)


def parse_extra_values(text: str | None, model_label: str = "model") -> dict:
    """The extra values text as a mapping with ``{{model_name}}`` filled in (ValueError otherwise)."""
    if text is None or not text.strip():
        return {}
    try:
        return parse_router_values(text, model_label)
    except ValueError:
        # parse_router_values also rejects a non-mapping modelServers; name the owned key instead.
        try:
            raw = yaml.safe_load(text)
        except yaml.YAMLError:
            raw = None
        if isinstance(raw, dict):
            check_extra_values(raw)
        raise


def _sets(extra: dict, parts: Sequence[str]) -> bool:
    """True when ``extra`` sets the key at ``parts``, something under it, or a non-mapping above it."""
    node = extra
    for depth, key in enumerate(parts):
        if not isinstance(node, dict) or key not in node:
            return False
        if depth == len(parts) - 1:
            return True
        node = node[key]
        if not isinstance(node, dict):
            return True
    return False


def check_extra_values(extra: dict, feature_paths: Mapping[tuple[str, ...], str] | None = None) -> None:
    """Refuse extra values that set a portal-owned key, or hide one under a non-mapping.

    ``feature_paths`` (``llmd_features.owned_by_features``) are the keys the router's switched-on
    features set; they are refused the same way, and the message names the feature.
    """
    for path in OWNED_PATHS:
        if _sets(extra, path.split(".")):
            raise ValueError(f"extra_values cannot set {path}; the portal owns it")
    for parts, feature in (feature_paths or {}).items():
        if _sets(extra, parts):
            raise ValueError(f"extra_values cannot set {'.'.join(parts)}; the feature {feature} sets it")


def _aggregated_skeleton(ha_mode: bool) -> dict:
    """The standalone chart defaults a single-pool router starts from, without images.

    Every co-located EPP replica is active where the bundle knows ``haMode``. Engine type,
    selector and port come from the deployment; the images come from the release.
    """
    epp: dict = {"replicas": 1}
    if ha_mode:
        epp["haMode"] = "all-active"
    epp["resources"] = {"requests": {"cpu": "8", "memory": "8Gi"}, "limits": {"memory": "16Gi"}}
    return {
        "router": {
            "epp": epp,
            "modelServers": {"matchLabels": {}},
            "inferencePool": {"create": False},
            "proxy": {
                "enabled": True,
                "proxyType": "envoy",
                "mode": "sidecar",
                "presets": {"envoy": {}},
                "resources": {"requests": {"cpu": "4", "memory": "8Gi"}, "limits": {"memory": "16Gi"}},
            },
        },
    }


def _skeleton(mode: str, release, ha_mode: bool) -> dict:
    if mode == "pd":
        values = default_llmd_values(
            "", epp_registry=release.epp_registry, epp_repository=release.epp_repository,
            epp_tag=release.epp_tag, serving_mode="pd",
        )
        del values["router"]["epp"]["image"]
        return values
    return _aggregated_skeleton(ha_mode)


def router_values(*, router: dict | None, mode: str, release, tags: dict, model_name: str, engine: str,
                  port: int, served_model: str | None) -> dict:
    """The ``router`` Helm values for one deployment. ``router`` is not modified."""
    feature_set = release.feature_set
    fs = llmd_features.get(feature_set)
    router = llmd_features.normalize_router(router, mode=mode, engine=engine, feature_set=feature_set)
    label = model_label(model_name)

    values = _skeleton(mode, release, fs.ha_mode)
    section = values["router"]

    epp_recipe = router.get("epp") or {}
    for key in ("replicas", "resources"):
        if key in epp_recipe:
            section["epp"][key] = copy.deepcopy(epp_recipe[key])
    proxy_recipe = router.get("proxy") or {}
    if "resources" in proxy_recipe:
        section.setdefault("proxy", {})["resources"] = copy.deepcopy(proxy_recipe["resources"])

    config_file = EPP_CONFIG_FILE[mode]
    section["epp"]["pluginsConfigFile"] = config_file
    section["epp"]["pluginsCustomConfig"] = {
        config_file: llmd_features.render_epp_config(
            router, mode=mode, feature_set=feature_set, served_model=served_model
        )
    }

    images = llmd_releases.images(release, tags)
    _set_images(section, images)

    # What the switched-on features add: their chart values, then the release's images at the
    # places of the slots they need. A feature never writes an image address itself.
    feature_images = _feature_images(fs, router, images["extra"])
    values = deep_merge(
        values, llmd_features.feature_values(router, mode=mode, engine=engine, feature_set=feature_set)
    )
    _set_feature_images(values, feature_images)

    extra = parse_extra_values(router.get("extra_values"), label)
    check_extra_values(
        extra, llmd_features.owned_by_features(router, mode=mode, engine=engine, feature_set=feature_set)
    )
    values = deep_merge(values, extra)
    section = values["router"]

    section["modelServers"] = {
        **section.get("modelServers", {}),
        "matchLabels": {LABEL_LLMD_MODEL: label},
        "targetPorts": [{"number": port}],
        "type": engine,
    }
    section["inferencePool"] = {**section.get("inferencePool", {}), "create": False}
    _set_images(section, images)
    _set_feature_images(values, feature_images)
    return values


def _set_images(section: dict, images: dict) -> None:
    section["epp"]["image"] = {**images["epp"], "pullPolicy": "IfNotPresent"}
    if images["envoy"]:
        proxy = section.setdefault("proxy", {})
        proxy.setdefault("presets", {}).setdefault("envoy", {})["image"] = images["envoy"]


def _feature_images(fs, router: dict, available: dict) -> dict[str, dict]:
    """Where in the values each image of a switched-on feature goes, and the image as the chart
    takes it. ValueError when the release has no image for a slot such a feature needs."""
    switched_on = router.get("features") or {}
    placed: dict[str, dict] = {}
    for key, feature in fs.features.items():
        if key not in switched_on:
            continue
        llmd_features.require_images(feature, available)
        for slot in feature.images:
            placed[fs.images[slot].values_path] = {**available[slot], "pullPolicy": "IfNotPresent"}
    return placed


def _set_feature_images(values: dict, placed: dict[str, dict]) -> None:
    for path, image in placed.items():
        *parents, last = path.split(".")
        node = values
        for key in parents:
            child = node.get(key)
            if not isinstance(child, dict):
                child = node[key] = {}
            node = child
        node[last] = dict(image)


def render_preview(router: dict | None, *, mode: str, engine: str, release, tags: dict | None = None) -> dict:
    """What the recipe editor shows: the values.yaml and EPP config a deployment would get."""
    tags = tags if tags is not None else llmd_releases.image_tags(release, None, pd=(mode == "pd"))
    values = router_values(
        router=router, mode=mode, release=release, tags=tags, model_name="model", engine=engine,
        port=8000, served_model=None,
    )
    epp = values["router"]["epp"]
    return {
        "values_yaml": yaml.safe_dump(values, sort_keys=False),
        "epp_config_yaml": epp["pluginsCustomConfig"][epp["pluginsConfigFile"]],
        "feature_set": release.feature_set,
        "release_id": str(release.id),
        "warnings": llmd_releases.moving_tags(tags),
    }

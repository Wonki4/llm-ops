"""Chart values the switched-on features add to a router, and which feature owns which key.

A feature is on when its key is in ``router["features"]``, also on a router whose EPP config is
written by hand (``advanced``): the containers a feature adds do not depend on who wrote the config.

A *value* is anything that is not a non-empty mapping: a scalar, a list, an empty mapping. Its
path is the keys that lead to it, kept as a tuple because a chart key may hold a dot
(``kubernetes.io/arch``). Two paths *touch* when one is the other or lies under it.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from typing import Any

from .model import FeatureSet, ValuesCtx

Path = tuple[str, ...]

# Where the recipe's own router sizes go. A feature may not write them: a size a person typed
# would be replaced without a word.
SIZE_PATHS: tuple[str, ...] = ("router.epp.replicas", "router.epp.resources", "router.proxy.resources")


def leaves(mapping: dict, prefix: Path = ()) -> Iterator[tuple[Path, Any]]:
    """Every value of ``mapping`` with its path."""
    for key, node in mapping.items():
        path = (*prefix, str(key))
        if isinstance(node, dict) and node:
            yield from leaves(node, path)
        else:
            yield path, node


def touch(a: Path, b: Path) -> bool:
    return a[: len(b)] == b or b[: len(a)] == a


def dotted(path: Path) -> str:
    return ".".join(path)


def _switched_on(router: dict, fs: FeatureSet) -> dict[str, dict]:
    """Inputs of the switched-on features, in the feature set's order."""
    chosen = router.get("features") or {}
    return {key: chosen[key] or {} for key in fs.features if key in chosen}


def _claims(router: dict, *, mode: str, engine: str, fs: FeatureSet) -> dict[Path, tuple[str, Any]]:
    """Path to (feature, value) for every value the switched-on features write.

    ValueError for a value on a key that is not the feature's to write, and for two features that
    write one key differently.
    """
    switched_on = _switched_on(router, fs)
    if not any(fs.features[key].chart_values for key in switched_on):
        return {}
    from app.services import llmd_render  # llmd_render imports this package

    reserved = [(tuple(path.split(".")), "the portal owns it") for path in llmd_render.OWNED_PATHS]
    reserved += [(tuple(slot.values_path.split(".")), "the portal owns it") for slot in fs.images.values()]
    reserved += [(tuple(path.split(".")), "the recipe's router sizes own it") for path in SIZE_PATHS]
    ctx = ValuesCtx(mode=mode, engine=engine, epp_replicas=(router.get("epp") or {}).get("replicas", 1))

    claims: dict[Path, tuple[str, Any]] = {}
    for key, inputs in switched_on.items():
        chart_values = fs.features[key].chart_values
        if chart_values is None:
            continue
        written = chart_values(inputs, ctx)
        if not isinstance(written, dict):
            raise ValueError(f"{key}: chart values must be a mapping")
        for path, value in leaves(written):
            for taken, owner in reserved:
                if touch(path, taken):
                    raise ValueError(f"{key} cannot set {dotted(path)}; {owner}")
            for other_path, (other, other_value) in claims.items():
                if touch(path, other_path) and (path != other_path or value != other_value):
                    raise ValueError(f"{other} and {key} both set {dotted(path)}")
            claims.setdefault(path, (key, value))
    return claims


def feature_values(router: dict, *, mode: str, engine: str, feature_set: str) -> dict:
    """The chart values the switched-on features add to ``router`` (as ``normalize_router`` returns
    it), as one new mapping. Never an image: the portal writes those from the release."""
    from . import get  # package init imports this module

    values: dict = {}
    for path, (_, value) in _claims(router, mode=mode, engine=engine, fs=get(feature_set)).items():
        node = values
        for key in path[:-1]:
            node = node.setdefault(key, {})
        node[path[-1]] = copy.deepcopy(value)
    return values


def owned_by_features(router: dict, *, mode: str, engine: str, feature_set: str) -> dict[Path, str]:
    """Path to feature for every key that is a switched-on feature's: the values it writes and
    the places of the images it needs. The recipe's extra values may set none of them."""
    from . import get  # package init imports this module

    fs = get(feature_set)
    owned = {path: key for path, (key, _) in _claims(router, mode=mode, engine=engine, fs=fs).items()}
    for key in _switched_on(router, fs):
        for slot in fs.features[key].images:
            owned.setdefault(tuple(fs.images[slot].values_path.split(".")), key)
    return owned

"""Scale a throughput measured at some replica counts to other counts. Pure functions, no I/O.

Counts are per pool: ``{"aggregated": 4}`` or ``{"prefill": 6, "decode": 4}``.
"""

import math

import yaml

from app.services import pd_serving
from app.services.llmd_features.render import fill_model_name

_PREFIX_FEATURES = {"prefix_cache", "prefix_affinity"}
# EPP plugins that send a prefix back to the replica that has it cached; `precise-` variants end the same.
_PREFIX_PLUGINS = ("prefix-cache-scorer", "prefix-cache-affinity-filter")


def replica_counts(serving_mode: str | None, replicas: int | None, pd_config: dict | None) -> dict[str, int | None]:
    """The replicas of each pool. A P/D pool without a count renders as one."""
    if serving_mode != "pd":
        return {"aggregated": replicas}
    counts = {role: ((pd_config or {}).get(role) or {}).get("replicas") for role in pd_serving.ROLES}
    return {role: 1 if count is None else count for role, count in counts.items()}


def replica_scaling(measured: dict, current: dict, *, affinity: bool, discount_percent: float) -> dict | None:
    """How a measurement at ``measured`` counts carries over to ``current``; None when it cannot.

    Replicas multiply capacity. The pools of a disaggregated serving depend on each other, so the
    one that grew least decides, and ``limiting`` names it when the ratio between them changed.
    Without a router that keeps a prefix on one replica (``affinity``), more replicas spread each
    prefix thinner and the cache hit rate falls below the measured one, so growth is discounted.
    """
    if measured.keys() != current.keys() or not all(
        type(count) is int and count >= 1 for count in (*measured.values(), *current.values())
    ):
        return None
    factors = {pool: current[pool] / measured[pool] for pool in measured}
    limiting = min(factors, key=factors.get)
    factor = factors[limiting]
    discount = discount_percent if factor > 1 and not affinity else 0
    if discount:
        # The measurement already ran at the measured counts: more replicas never mean less than that.
        factor = max(factor * (1 - discount / 100), 1)
    return {
        "measured": measured,
        "current": current,
        "limiting": limiting if len(set(factors.values())) > 1 else None,
        "affinity": affinity,
        "discount_percent": discount,
        "factor": factor,
    }


def scaled_rates(rates: dict, scaling: dict) -> dict[str, int]:
    return {key: math.floor(round(value * scaling["factor"], 6)) for key, value in rates.items()}


def routes_by_prefix(router: dict | None) -> bool:
    """The recipe or deployment ``router`` sends a prefix back to the replica that has it cached."""
    if router is None:
        return True  # renders the mode's default features, which include it
    if not router.get("advanced"):
        return bool(_PREFIX_FEATURES & set(router.get("features") or {}))
    config = yaml.safe_load(fill_model_name(router["advanced"]["epp_config"], "model"))
    used = {
        entry.get("pluginRef")
        for profile in config.get("schedulingProfiles") or []
        for entry in profile.get("plugins") or []
    }
    return any(
        plugin.get("type", "").endswith(_PREFIX_PLUGINS)
        # Without scheduling profiles the EPP uses every plugin.
        and (not used or (plugin.get("name") or plugin["type"]) in used)
        for plugin in config.get("plugins") or []
    )

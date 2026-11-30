"""Whether a capacity measurement still describes a deployment, and why not.

The one judgement shared by the serving screens and the limit proposal: a
measurement counts only while the deployment it was taken on is unchanged.
"""

import math

from app.services import aggregated_router, pd_serving
from app.services.benchmark_credentials import public_snapshot

DIMENSIONS = ("rpm", "input_tpm", "output_tpm")
DEFAULT_NO_AFFINITY_DISCOUNT = 20.0


def measurement_matches(run, dep) -> bool:
    stored = (run.params or {}).get("_capacity_identity")
    if not stored:
        return False
    try:
        from app.services.capacity_identity import deployment_identity
    except ModuleNotFoundError as exc:
        if exc.name != "app.services.capacity_identity":
            raise
        return False
    return stored == deployment_identity(dep)


def matches_at_replicas(run, dep, replicas: int) -> bool:
    """The measurement matches the deployment as it would be with ``replicas`` replicas."""
    stored = (run.params or {}).get("_capacity_identity")
    if not stored:
        return False
    from app.services.capacity_identity import deployment_identity

    return stored == deployment_identity(dep, replicas=replicas)


def replica_scaling(run, dep, discount_percent: float) -> dict | None:
    """How to scale a measurement whose only difference is the replica count.

    Replicas multiply capacity. Without a router that keeps a prefix on one
    replica, more replicas spread each prefix thinner and the cache hit rate
    falls below the measured one, so scaling up is discounted.
    """
    if pd_serving.is_pd(dep):
        return None
    measured = (run.serving_snapshot or {}).get("replicas")
    current = dep.replicas
    if (
        type(measured) is not int
        or measured < 1
        or type(current) is not int
        or current < 1
        or measured == current
        or not matches_at_replicas(run, dep, measured)
    ):
        return None
    affinity = aggregated_router.enabled(dep)
    discount = discount_percent if current > measured and not affinity else 0
    factor = current / measured * (1 - discount / 100)
    if current > measured:
        # The measurement already ran at the measured count: more replicas never mean less than that.
        factor = max(factor, 1)
    return {
        "measured_replicas": measured,
        "replicas": current,
        "affinity": affinity,
        "discount_percent": discount,
        "factor": factor,
    }


def deployment_evidence(run, dep, discount_percent: float = DEFAULT_NO_AFFINITY_DISCOUNT):
    """``(entry, None)`` while the measurement counts, otherwise ``(None, reason)``."""
    from app.api.benchmarks import _serving_snapshot

    search = (run.result or {}).get("capacity_search") or {}
    rates = (search.get("best") or {}).get("slo_rates") or {}
    scaling = None
    if not measurement_matches(run, dep):
        scaling = replica_scaling(run, dep, discount_percent)
        if scaling is None:
            return None, "config_changed"
    if (
        search.get("scope") != "deployment"
        or search.get("confirmed") is not True
        or not all(isinstance(rates.get(k), (float, int)) and 0 <= rates[k] < float("inf") for k in DIMENSIONS)
    ):
        return None, "unconfirmed"
    if (
        run.cluster_id != dep.cluster_id
        or run.k8s_namespace != dep.namespace
        or dep.status != "Ready"
        or not dep.ready_replicas
        or (dep.serving_mode != "pd" and dep.ready_replicas < dep.replicas)
    ):
        return None, "not_ready"
    # Retired candidate measurements and URL-only/router measurements cannot establish a live deployment's capacity.
    if not (
        run.ephemeral
        or (
            run.validation_attempt_id
            and dep.validation_state == "published"
            and run.validation_attempt_id == dep.validation_attempt_id
        )
    ):
        return None, "superseded"
    expected = public_snapshot(_serving_snapshot(dep))
    measured = public_snapshot(run.serving_snapshot or {})
    if any(measured.get(k) != v for k, v in expected.items() if not (scaling and k == "replicas")):
        return None, "snapshot_changed"
    scaled = {k: math.floor(round(rates[k] * scaling["factor"], 6)) for k in DIMENSIONS} if scaling else rates
    return {"rates": scaled, "measured_rates": rates, "scaling": scaling}, None


def _whole(rates: dict) -> dict:
    return {k: math.floor(rates[k]) for k in DIMENSIONS}


def deployment_capacity_summary(dep, runs, discount_percent: float = DEFAULT_NO_AFFINITY_DISCOUNT) -> dict:
    """What the serving screens show for one deployment.

    ``runs`` are its succeeded capacity-search runs, newest first. The newest
    one that still counts wins, as in the limit proposal; when none does, the
    newest run's reason explains why.
    """
    summary = dict.fromkeys(("reason", "run_id", "measured_at", "measured_rates", "rates", "scaling"))
    if not runs:
        return {"status": "none", **summary}
    newest_reason = None
    for position, run in enumerate(runs):
        entry, reason = deployment_evidence(run, dep, discount_percent)
        if entry:
            return {
                "status": "scaled" if entry["scaling"] else "valid",
                **summary,
                "run_id": run.id,
                "measured_at": run.created_at,
                **entry,
                # Limits are whole numbers; the screens show the same.
                "rates": _whole(entry["rates"]),
                "measured_rates": _whole(entry["measured_rates"]),
            }
        if position == 0:
            newest_reason = reason
    return {"status": "stale", **summary, "reason": newest_reason, "run_id": runs[0].id,
            "measured_at": runs[0].created_at}


# The defaults of the recipe screen's throughput scenario.
ESTIMATE_SCENARIO = {"input_tokens": 100_000, "output_tokens": 1_000, "concurrency": 8, "shared_prefix_percent": 90}
_ESTIMATE_RANGES = ("rpm", "input_tpm", "output_tpm")


def deployment_estimate_summary(throughput: dict, replicas: int, recipe_id=None) -> dict:
    """The recipe estimate as a reference figure for the whole deployment.

    The estimator answers per replica, so ordinary serving is multiplied by
    the replica count. A disaggregated pair is reported as one pair.
    """
    status_, scope = throughput.get("status"), throughput.get("scope")
    factor = replicas if scope == "replica" and isinstance(replicas, int) and replicas >= 1 else 1
    ranges = dict.fromkeys(_ESTIMATE_RANGES)
    if status_ == "estimated":
        for key in _ESTIMATE_RANGES:
            value = throughput.get(key)
            if isinstance(value, (list, tuple)) and len(value) == 2:
                ranges[key] = [math.floor(round(v * factor, 6)) for v in value]
    return {
        "status": status_, "reason": throughput.get("reason"), "scope": scope, "replicas": replicas,
        **ranges, "scenario": dict(ESTIMATE_SCENARIO), "recipe_id": recipe_id,
    }

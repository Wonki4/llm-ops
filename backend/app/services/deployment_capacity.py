"""Whether a capacity measurement still describes a deployment, and why not.

The one judgement shared by the serving screens and the limit proposal: a
measurement counts only while the deployment it was taken on is unchanged.
"""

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


def deployment_evidence(run, dep, discount_percent: float = DEFAULT_NO_AFFINITY_DISCOUNT):
    """``(entry, None)`` while the measurement counts, otherwise ``(None, reason)``."""
    from app.api.benchmarks import _serving_snapshot

    search = (run.result or {}).get("capacity_search") or {}
    rates = (search.get("best") or {}).get("slo_rates") or {}
    if not measurement_matches(run, dep):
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
    if any(measured.get(k) != v for k, v in expected.items()):
        return None, "snapshot_changed"
    return {"rates": rates, "measured_rates": rates, "scaling": None}, None

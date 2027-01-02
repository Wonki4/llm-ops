"""Whether a capacity measurement still describes a deployment, and why not.

The one judgement shared by the serving screens and the limit proposal: a
measurement counts only while the deployment runs what was measured. It may
have been taken on the deployment itself or by a validation of its recipe.
"""

import math
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from sqlalchemy import or_, select

from app.db.models.custom_benchmark_run import CustomBenchmarkRun as Run
from app.db.models.custom_model_deployment import CustomModelDeployment as Deployment
from app.db.models.custom_recipe_validation import CustomValidationAttempt as Attempt
from app.db.models.custom_recipe_validation import CustomValidationCandidate as Candidate
from app.services import aggregated_router, llmd_releases, pd_serving
from app.services.benchmark_credentials import public_snapshot
from app.services.capacity_identity import (
    deployment_identity,
    runs_configuration,
    validated_configurations,
    with_counts_of,
)
from app.services.capacity_scaling import replica_counts, replica_scaling, routes_by_prefix, scaled_rates

DIMENSIONS = ("rpm", "input_tpm", "output_tpm")
DEFAULT_NO_AFFINITY_DISCOUNT = 20.0
WORKLOAD_KEYS = (
    "random_input_len",
    "random_output_len",
    "max_concurrency",
    "cache_ratio",
    "input_length_mode",
    "input_len",
    "output_len",
    "max_model_len",
    "dataset_name",
    "workload_type",
    "scenario",
)


@dataclass
class Measurement:
    """A capacity-search run. ``candidate`` and ``assets``, what its validation deployed, are set only
    when that validation attempt passed; ``recipe_ids`` are the recipes it speaks for."""

    run: Any
    candidate: Any = None
    assets: dict | None = None
    recipe_ids: frozenset = frozenset()

    @cached_property
    def configurations(self) -> list[dict]:
        return validated_configurations(self.candidate, self.assets) if self.candidate is not None else []

    def concerns(self, dep) -> bool:
        """The run measured ``dep`` or a validation of its recipe. Whether it still counts is another question."""
        return self.run.deployment_id == dep.id or (dep.recipe_id is not None and dep.recipe_id in self.recipe_ids)


async def live_deployments(db) -> list[Deployment]:
    """Every deployment but the ones a validation started for itself."""
    rows = (await db.execute(select(Deployment))).scalars().all()
    return [d for d in rows if d.validation_state not in ("candidate", "retired")]


async def load_measurements(db, *, deployments=None, run_id=None, offset=0, limit=None) -> list[Measurement]:
    """Succeeded capacity-search runs, newest first; with ``deployments``, only the ones that concern them."""
    outcome = Attempt.state["outcome"].as_string()
    stmt = (
        select(Run, Candidate, outcome, Attempt.state["assets"], Deployment.recipe_id)
        .outerjoin(Attempt, Run.validation_attempt_id == Attempt.id)
        .outerjoin(Candidate, Attempt.candidate_id == Candidate.id)
        # A search gives the recipe it saved to the deployment it measured, not to the candidate.
        .outerjoin(Deployment, Run.deployment_id == Deployment.id)
        .where(Run.status == "succeeded", Run.result[("capacity_search", "scope")].as_string().is_not(None))
        .order_by(Run.created_at.desc(), Run.id.desc())
        .offset(offset)
        .limit(limit)
    )
    if run_id is not None:
        stmt = stmt.where(Run.id == run_id)
    if deployments is not None:
        recipes = {d.recipe_id for d in deployments if d.recipe_id}
        stmt = stmt.where(or_(
            Run.deployment_id.in_([d.id for d in deployments]),
            Candidate.recipe_id.in_(recipes),
            Deployment.recipe_id.in_(recipes),
        ))
    return [
        Measurement(run, candidate, assets, frozenset({candidate.recipe_id, recipe_id} - {None}))
        if result == "passed" else Measurement(run)
        for run, candidate, result, assets, recipe_id in (await db.execute(stmt)).all()
    ]


def measurement_matches(run, dep) -> bool:
    """The run measured this very deployment, unchanged since but for its replica counts."""
    stored = (run.params or {}).get("_capacity_identity")
    if not stored or run.deployment_id != dep.id:
        return False
    return stored == deployment_identity(dep, run.serving_snapshot or {})


def _all_ready(dep, counts: dict) -> bool:
    if dep.status != "Ready" or not dep.ready_replicas or not all(counts.values()):
        return False
    if not pd_serving.is_pd(dep):
        return dep.ready_replicas >= dep.replicas
    # Scaling a pool from the portal stores its count before its pods are up.
    pools = dep.pd_status or {}
    return all(((pools.get(role) or {}).get("ready") or 0) >= count for role, count in counts.items())


def _router_applied(dep) -> bool:
    """A deployment served through an llm-d router has one, and it runs the settings of the row."""
    return not dep.router_apply_error and (dep.router_stack_id is not None or not aggregated_router.routed(dep))


def _keeps_prefixes(dep) -> bool:
    """Requests reach the deployment through its llm-d router, and that router routes by prefix."""
    return (
        aggregated_router.routed(dep)
        and not dep.router_cutover_pending
        and routes_by_prefix(dep.router)
    )


def _shares_router(dep) -> bool:
    """The deployment links to a router it did not create, which may carry other models too."""
    return dep.router_stack_id is not None and not dep.router_stack_created


def workload_of(run) -> dict:
    """The request shape the run measured with."""
    params = run.params or {}
    return {k: params[k] for k in WORKLOAD_KEYS if k in params and isinstance(params[k], (str, int, float))}


def _release_change(measurement, dep) -> dict | None:
    """The llm-d release ids when the deployment runs another release than was measured, or the same
    release with other image tags."""
    if not measurement.configurations:
        return None
    measured, tags = (measurement.configurations[0].get(key) for key in ("llmd_release_id", "llmd_image_tags"))
    current = dep.llmd_release_id
    if not measured or not current:
        return None
    same = str(measured) == str(current) and _same_tags(tags, dep.llmd_image_tags)
    return None if same else {"measured": str(measured), "current": str(current)}


def _same_tags(measured: dict | None, current: dict | None) -> bool:
    """Whether two rows of one release name the same image tags. Without tags on a row the
    release's own are used.

    The EPP, Envoy and sidecar tags are compared whole. A release's other images are compared
    only where both rows name them: a release in use may be given an image it did not have, and
    a row whose tags were settled before that does not name it. Nothing it runs changed."""
    if not measured or not current:
        return True
    own = llmd_releases.OWN_IMAGES
    if {key: measured[key] for key in own if key in measured} != {key: current[key] for key in own if key in current}:
        return False
    return all(current[key] == tag for key, tag in measured.items() if key not in own and key in current)


def measured_counts(run) -> dict[str, int | None]:
    """The replicas of each pool the run measured."""
    snapshot = run.serving_snapshot or {}
    return replica_counts(*(snapshot.get(key) for key in ("serving_mode", "replicas", "pd_config")))


def deployment_evidence(
    measurement, dep, discount_percent: float = DEFAULT_NO_AFFINITY_DISCOUNT, *, per_replica: bool = False
):
    """``(entry, None)`` while the measurement counts for ``dep``, otherwise ``(None, reason)``.

    What it says of one replica holds however many are asked for or up, none included. With
    ``per_replica`` they are not looked at, and the rates are the measured ones.
    """
    from app.api.benchmarks import _serving_snapshot

    run = measurement.run
    if run.cluster_id != dep.cluster_id:
        return None, "other_cluster"  # GPU type names are given per cluster
    own = measurement_matches(run, dep)
    # A change made in the cluster is not in the row that is compared.
    if dep.live_changes or not (
        own or any(runs_configuration(dep, measured) for measured in measurement.configurations)
    ):
        return None, "config_changed"
    if _shares_router(dep):
        return None, "shared_router"
    search = (run.result or {}).get("capacity_search") or {}
    rates = (search.get("best") or {}).get("slo_rates") or {}
    # A validation candidate has a router of its own, so what its attempt measured through it is the candidate's.
    scoped = search.get("scope") == "deployment" or (search.get("scope") == "endpoint" and run.validation_attempt_id)
    if (
        not scoped
        or search.get("confirmed") is not True
        or not all(isinstance(rates.get(k), (float, int)) and 0 <= rates[k] < float("inf") for k in DIMENSIONS)
    ):
        return None, "unconfirmed"
    snapshot = run.serving_snapshot or {}
    measured = measured_counts(run)
    current = replica_counts(dep.serving_mode, dep.replicas, dep.pd_config)
    if per_replica:
        if measured.keys() != current.keys() or not all(measured.values()):
            return None, "config_changed"
        current = measured
    if not (per_replica or _all_ready(dep, current)) or not _router_applied(dep):
        return None, "not_ready"
    # Retired candidate measurements and URL-only/router measurements cannot establish a live deployment's capacity.
    if measurement.candidate is None and not (
        run.ephemeral
        or (
            run.validation_attempt_id
            and dep.validation_state == "published"
            and run.validation_attempt_id == dep.validation_attempt_id
        )
    ):
        return None, "superseded"
    if own:
        expected = public_snapshot(with_counts_of(_serving_snapshot(dep), snapshot))
        if any(public_snapshot(snapshot).get(k) != v for k, v in expected.items()):
            return None, "snapshot_changed"
    scaling = None
    if measured != current:
        scaling = replica_scaling(
            measured, current, affinity=_keeps_prefixes(dep), discount_percent=discount_percent
        )
        if scaling is None:
            return None, "config_changed"
    rates = {k: rates[k] for k in DIMENSIONS}
    return {
        "rates": scaled_rates(rates, scaling) if scaling else rates,
        "measured_rates": rates,
        "scaling": scaling,
        "source": "deployment" if own else "recipe",
        "workload": workload_of(run),
        "llmd_release": _release_change(measurement, dep),
    }, None


def _whole(rates: dict) -> dict:
    return {k: math.floor(rates[k]) for k in DIMENSIONS}


def deployment_capacity_summary(
    dep, measurements: list[Measurement], discount_percent: float = DEFAULT_NO_AFFINITY_DISCOUNT
) -> dict:
    """What the serving screens show for one deployment.

    ``measurements`` are the ones that concern it, newest first. The newest one
    that still counts wins, as in the limit proposal. When none does, the newest
    one that measured these settings explains why, and otherwise the newest.
    """
    summary = dict.fromkeys((
        "reason", "run_id", "measured_at", "measured_rates", "rates", "scaling", "source", "workload", "llmd_release",
    ))
    if not measurements:
        return {"status": "none", **summary}
    refused = []
    for measurement in measurements:
        entry, reason = deployment_evidence(measurement, dep, discount_percent)
        if entry:
            return {
                "status": "scaled" if entry["scaling"] else "valid",
                **summary,
                "run_id": measurement.run.id,
                "measured_at": measurement.run.created_at,
                **entry,
                # Limits are whole numbers; the screens show the same.
                "rates": _whole(entry["rates"]),
                "measured_rates": _whole(entry["measured_rates"]),
            }
        refused.append((measurement.run, reason))
    described = (item for item in refused if item[1] not in ("other_cluster", "config_changed"))
    run, reason = next(described, refused[0])
    return {"status": "stale", **summary, "reason": reason, "run_id": run.id, "measured_at": run.created_at}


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

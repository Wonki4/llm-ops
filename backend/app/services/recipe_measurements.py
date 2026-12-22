"""The throughput that passed validations measured with exactly a recipe's settings."""

import json

from sqlalchemy import func, or_, select

from app.db.models.custom_benchmark_run import CustomBenchmarkRun as Run
from app.db.models.custom_llmd_release import CustomLlmdRelease as Release
from app.db.models.custom_recipe_validation import CustomValidationAttempt as Attempt
from app.services import pd_serving
from app.services.recipe_validation_marks import current_settings, measured_settings, passed_candidates
from app.services.recipe_validations import unpack
from app.services.validation_protocol import number

RATES = ("rpm", "input_tpm", "output_tpm")
OBJECTIVES = ("ttft_ms", "tpot_ms", "e2el_ms", "max_error_percent", "min_slo_percent")
# Reasons a load point fails because the server could not keep up. The others are the load generator's.
OVERLOADED = {"errors", "latency"}


def _confirmed_search(run) -> dict | None:
    """The run's capacity search when it confirmed a load and recorded all three rates.

    Its scope is not checked: a candidate behind its own router records ``endpoint``, and that
    router serves nothing but the candidate.
    """
    search = (run.result or {}).get("capacity_search") or {}
    rates = (search.get("best") or {}).get("slo_rates") or {}
    if search.get("confirmed") is not True or not all(number(rates.get(k)) and rates[k] >= 0 for k in RATES):
        return None
    return search


def _may_be_higher(search: dict) -> bool:
    """No load above the confirmed one overloaded the server, so the search ended for another reason."""
    best = search["best"].get("target_rate") or 0
    above = [p for p in search.get("probes") or [] if (p.get("target_rate") or 0) > best and not p.get("passed")]
    return not any(OVERLOADED & set(probe.get("reasons") or []) for probe in above)


def _pools(config, get) -> list[dict]:
    """The GPUs and replicas of a recipe or a deployment snapshot, one entry per pool.

    A validation always deploys one replica of an aggregated recipe.
    """
    if get(config, "serving_mode") != "pd":
        return [{"role": "aggregated", "gpu_type": get(config, "gpu_type"), "gpu_count": get(config, "gpu_count"),
                 "replicas": 1}]
    pools = []
    for role in pd_serving.ROLES:
        own = (get(config, "pd_config") or {}).get(role) or {}
        count, replicas = own.get("gpu_count"), own.get("replicas")
        pools.append({
            "role": role,
            "gpu_type": own.get("gpu_type") or get(config, "gpu_type"),
            "gpu_count": get(config, "gpu_count") if count is None else count,
            "replicas": 1 if replicas is None else replicas,
        })
    return pools


def _measured_pools(evidence, recipe) -> list[dict]:
    """What the candidate ran on. A validation may name another GPU than the recipe does."""
    measured = _pools(unpack(evidence.candidate)["deployment"], dict.get)
    return [
        {**pool, "gpu_differs": bool(own["gpu_type"]) and own["gpu_type"] != pool["gpu_type"]}
        for pool, own in zip(measured, _pools(recipe, getattr), strict=True)
    ]


def _entry(run, evidence, search, pools) -> dict:
    params = run.params or {}
    return {
        "run_id": str(run.id),
        "measured_at": run.finished_at or run.created_at,
        "validation": {"id": str(evidence.job_id), "name": evidence.job_name},
        "rates": {key: search["best"]["slo_rates"][key] for key in RATES},
        "may_be_higher": _may_be_higher(search),
        "workload": {
            "workload_type": params.get("workload_type", "synthetic"),
            "input_length_mode": params.get("input_length_mode", "tokenizer"),
            **{key: params.get(key) for key in ("random_input_len", "random_output_len", "max_concurrency")},
            "cache_ratio": params.get("cache_ratio", 0),
            "scenario_id": (params.get("scenario") or {}).get("id"),
        },
        "slo": {key: value for key, value in (params.get("slo") or {}).items() if key in OBJECTIVES},
        "pools": pools,
        "cluster_id": str(run.cluster_id) if run.cluster_id else None,
    }


async def measured_throughput(db, recipe) -> dict:
    """The newest measurement per set of conditions, newest first. Reads the database only."""
    current = current_settings(recipe)
    matching = {
        found.candidate.id: found
        for found in (await passed_candidates(db, [recipe])).get(recipe.id, [])
        if current is not None and await measured_settings(db, found) == current
    }
    rows = await db.execute(
        select(Run, Attempt.candidate_id, Attempt.state)
        .join(Attempt, Run.validation_attempt_id == Attempt.id)
        .where(Attempt.candidate_id.in_(list(matching)), Run.kind == "performance", Run.status == "succeeded")
        .order_by(func.coalesce(Run.finished_at, Run.created_at).desc())
    )
    measured = [
        (run, matching[candidate_id], search)
        for run, candidate_id, state in rows.all()
        if (state or {}).get("outcome") == "passed" and (search := _confirmed_search(run))
    ]

    named = {found.release_id for found in matching.values()} - {None}
    releases = await db.scalars(select(Release).where(or_(Release.is_default, Release.id.in_(named))))
    releases = {release.id: release for release in releases.all()}
    entries: dict[str, dict] = {}
    for run, evidence, search in measured:
        entry = _entry(run, evidence, search, _measured_pools(evidence, recipe))
        conditions = [entry[key] for key in ("workload", "slo", "pools", "cluster_id")]
        conditions.append(((run.params or {}).get("scenario") or {}).get("input_hash"))
        release = releases.get(evidence.release_id)
        entry["llmd_release"] = release and {
            "id": str(release.id), "name": release.name, "is_default": release.is_default,
        }
        entries.setdefault(json.dumps(conditions, sort_keys=True), entry)
    first = next(iter(matching.values()), None)
    return {
        "measurements": list(entries.values()),
        "passed_without_search": (
            {"id": str(first.job_id), "name": first.job_name} if first and not entries else None
        ),
        "default_release": next((r.name for r in releases.values() if r.is_default), None),
    }

"""What a validation says one replica of a model can take.

A disaggregated serving has no single replica: its value is for a set of both pools, such as 3 for the
prefill and 2 for the decode.
"""

import math
from collections.abc import Mapping

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.custom_benchmark_run import CustomBenchmarkRun as Run
from app.services import pd_serving
from app.services.capacity_scaling import replica_counts
from app.services.deployment_capacity import DIMENSIONS, deployment_evidence, load_measurements, measured_counts
from app.services.replica_history import sets

RESERVE = 0.2  # for what a test does not show
# Reported by more than this over what the requests had in common, the rest was left from the round before.
_LEFT_OVER = 0.05
# From this share on, the pools of a P/D deployment report as cached what the decode got from the prefill.
ALL_CACHED = 0.99


def basis_of(dep, saved: Mapping | None, measured: Mapping | None) -> dict[str, int]:
    """The replicas the values of a deployment are for.

    The ratio of the pools can change any day. It must not change what a saved value means, so its own comes first.
    """
    if not pd_serving.is_pd(dep):
        return {"aggregated": 1}
    pools = set(pd_serving.ROLES)
    if saved and saved.keys() == pools:
        return dict(saved)
    counts = measured if measured and measured.keys() == pools else replica_counts("pd", None, dep.pd_config)
    counts = {pool: counts[pool] or 1 for pool in pd_serving.ROLES}
    together = math.gcd(*counts.values())
    return {pool: count // together for pool, count in counts.items()}


async def fitting_run(db: AsyncSession, dep) -> Run | None:
    """The newest validation of what the deployment runs, however many replicas of it are up."""
    for measurement in await load_measurements(db, deployments=[dep]):
        entry, _ = deployment_evidence(measurement, dep, per_replica=True)
        if entry:
            return measurement.run
    return None


def cached_share(run, pd: bool = False) -> tuple[float, str]:
    """How much of the input the server read from its cache, from 0 to 1, and who says so.

    ``requests``: the answers. ``server``: the metrics of the server. ``load``: nobody, so it is what the
    requests had in common, the most there can be. The value is then rather too low than too high.
    """
    shared = ((run.params or {}).get("cache_ratio") or 0) / 100
    metrics = (run.result or {}).get("metrics") or {}
    cached, inputs = metrics.get("total_cached_tokens"), metrics.get("total_input_tokens")
    reported = {
        "requests": cached / inputs if cached is not None and inputs else None,
        "server": (metrics.get("cache") or {}).get("hit_rate"),
    }
    for source, share in reported.items():
        if share is None or (pd and share >= ALL_CACHED):
            continue
        if 0 <= share <= round(shared + _LEFT_OVER, 6):
            return share, source
    return shared, "load"


def _lengths(run) -> tuple[int, int] | None:
    """The mean input and output of a request."""
    metrics = (run.result or {}).get("metrics") or {}
    keys = ("completed", "total_input_tokens", "total_output_tokens")
    completed, inputs, outputs = (metrics.get(key) for key in keys)
    if completed and inputs is not None and outputs is not None:
        return round(inputs / completed), round(outputs / completed)
    params = run.params or {}
    if params.get("workload_type") == "agentic_replay":
        return None  # its settings hold lengths too, but of other requests
    lengths = params.get("random_input_len"), params.get("random_output_len")
    return lengths if all(lengths) else None


def value_of(run, basis: Mapping[str, int], input_known: bool = True) -> dict:
    """The measured rates for ``basis``, without the input read from the cache and with the reserve taken off."""
    measured = run.result["capacity_search"]["best"]["slo_rates"]
    one = (1 - RESERVE) / sets(measured_counts(run), basis)
    rates = {key: max(1, math.floor(round(measured[key] * one, 6))) for key in DIMENSIONS}

    share, source, unknown = None, None, None
    if (run.params or {}).get("workload_type") == "agentic_replay":
        # The same conversations over and over, so most of the input was in the cache, and nobody knows how much.
        unknown = "replayed"
    else:
        share, source = cached_share(run, pd="prefill" in basis)
        if share >= 1:
            unknown = "cached"
        elif not input_known:
            unknown = "pd"
    fresh = None if unknown else max(1, math.floor(round(measured["input_tpm"] * one * (1 - share), 6)))
    lengths = _lengths(run)
    return {
        "run_id": run.id,
        "measured_at": run.created_at,
        "rates": {**rates, "input_tpm": fresh},
        "input_unknown": unknown,
        "shape": lengths and {"input_tokens": lengths[0], "output_tokens": lengths[1], "cached": share},
        "cached_from": source,
    }

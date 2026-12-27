"""What a validation says one replica can take."""

import math
from types import SimpleNamespace

import pytest

from app.services.measured_value import basis_of, cached_share, fitting_run, value_of
from tests.test_recipe_deployment_capacity import (
    PD,
    RATES,
    START,
    WORKLOAD,
    add_cluster,
    add_recipe,
    deploy,
    ready,
    search,
    validate,
)
from tests.test_recipe_validations import db, protocol, user  # noqa: F401

ONE = {"aggregated": 1}


def run(metrics=None, snapshot=None, rates=RATES, **load):
    result = {"capacity_search": search(best={"slo_rates": rates})}
    if metrics is not None:
        result["metrics"] = metrics
    snapshot = {"replicas": 2} if snapshot is None else snapshot
    return SimpleNamespace(
        id="run", created_at=START, params={**WORKLOAD, **load}, result=result, serving_snapshot=snapshot
    )


def pools(prefill, decode):
    return {"serving_mode": "pd", "pd_config": {"prefill": {"replicas": prefill}, "decode": {"replicas": decode}}}


# ─── What the values are of ───────────────────────────────────


def deployed(**fields):
    return SimpleNamespace(**{"serving_mode": "aggregated", "replicas": 5, "pd_config": None, **fields})


def test_ordinary_serving_is_by_the_replica():
    assert basis_of(deployed(), None, {"aggregated": 4}) == ONE
    assert basis_of(deployed(replicas=0), {"prefill": 3, "decode": 2}, None) == ONE


@pytest.mark.parametrize(("saved", "measured", "configured", "expected"), [
    ({"prefill": 3, "decode": 2}, {"prefill": 1, "decode": 1}, (4, 4), (3, 2)),
    (None, {"prefill": 6, "decode": 4}, (4, 4), (3, 2)),
    (ONE, {"prefill": 6, "decode": 4}, (4, 4), (3, 2)),
    (None, None, (6, 3), (2, 1)),
    (None, None, (0, 3), (1, 3)),
    (None, None, (None, 0), (1, 1)),
])  # fmt: skip
def test_disaggregated_serving_is_by_a_set_of_both_pools(saved, measured, configured, expected):
    prefill, decode = expected
    assert basis_of(deployed(**pools(*configured)), saved, measured) == {"prefill": prefill, "decode": decode}


# ─── The validation that counts ───────────────────────────────


async def test_neither_the_ready_replicas_nor_their_number_matters(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    *_, old = await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster, replicas=4)
    dep.ready_replicas = 1
    assert (await fitting_run(db, dep)).id == old.id
    dep.replicas, dep.ready_replicas, dep.status = 0, 0, "Stopped"
    *_, new = await validate(db, user, protocol, recipe, cluster, days=1)
    assert (await fitting_run(db, dep)).id == new.id
    # A newer one of other settings does not hide it.
    recipe.image = "registry/engine:v2"
    await validate(db, user, protocol, recipe, cluster, days=2)
    assert (await fitting_run(db, dep)).id == new.id
    dep.image = "registry/engine:v3"
    assert await fitting_run(db, dep) is None


async def test_a_disaggregated_deployment_with_a_stopped_pool(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db, **PD), await add_cluster(db)
    *_, measured = await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster, prefill_replicas=6, decode_replicas=1)
    dep.pd_status = {"prefill": {"ready": 6}, "decode": {"ready": 0}}
    assert (await fitting_run(db, dep)).id == measured.id


async def test_a_published_deployment_that_was_stopped(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    *_, published, measured = await validate(db, user, protocol, recipe, cluster)
    published.validation_state = "published"
    ready(published)
    published.replicas, published.ready_replicas, published.status = 0, 0, "Stopped"
    assert (await fitting_run(db, published)).id == measured.id


async def test_what_was_measured_differently_does_not_count(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    *_, measured = await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster, replicas=2)
    dep.router_apply_error = "Argo CD refused the application"
    assert await fitting_run(db, dep) is None
    dep.router_apply_error = None
    assert await fitting_run(db, dep) is not None
    # Without the number of replicas it says nothing of one of them.
    measured.serving_snapshot = {k: v for k, v in measured.serving_snapshot.items() if k != "replicas"}
    assert await fitting_run(db, dep) is None


# ─── The value ────────────────────────────────────────────────


def test_a_fifth_less_for_one_replica_and_without_the_cached_input():
    assert value_of(run(), ONE) == {
        "run_id": "run", "measured_at": START, "rates": {"rpm": 192, "input_tpm": 78_643, "output_tpm": 98_304},
        "input_unknown": None, "shape": {"input_tokens": 4096, "output_tokens": 512, "cached": 0.9},
        "cached_from": "load",
    }  # fmt: skip


def test_a_set_of_both_pools():
    found = value_of(run(snapshot=pools(6, 4)), {"prefill": 3, "decode": 2})
    assert found["rates"] == {"rpm": 192, "input_tpm": 78_643, "output_tpm": 98_304}
    # The pool with the fewest sets decides.
    assert value_of(run(snapshot=pools(6, 2)), {"prefill": 3, "decode": 2})["rates"]["rpm"] == 384


TOKENS = {"completed": 100, "total_input_tokens": 400_000, "total_output_tokens": 50_000}


@pytest.mark.parametrize(("metrics", "ratio", "expected"), [
    ({**TOKENS, "total_cached_tokens": 352_000, "cache": {"hit_rate": 0.7}}, 90, (0.88, "requests")),
    ({**TOKENS, "total_cached_tokens": 0}, 90, (0, "requests")),
    ({**TOKENS, "cache": {"hit_rate": 0.7}}, 90, (0.7, "server")),
    ({**TOKENS, "cache": {"hit_rate": None}}, 90, (0.9, "load")),
    ({**TOKENS, "total_cached_tokens": 380_000}, 90, (0.95, "requests")),
    ({**TOKENS, "total_cached_tokens": 384_000, "cache": {"hit_rate": 0.7}}, 90, (0.7, "server")),
    ({**TOKENS, "total_cached_tokens": 400_000, "cache": {"hit_rate": 0.99}}, 90, (0.9, "load")),
    ({"total_cached_tokens": 0, "total_input_tokens": 0}, 50, (0.5, "load")),
    ({}, None, (0, "load")),
    (None, 90, (0.9, "load")),
])  # fmt: skip
def test_where_the_cached_share_comes_from(metrics, ratio, expected):
    """More than the requests had in common was not shared by them: it was left from the round before."""
    assert cached_share(run(metrics, cache_ratio=ratio)) == (pytest.approx(expected[0]), expected[1])


def test_a_disaggregated_serving_that_reports_all_of_it_as_cached_is_not_believed():
    """What the decode pool got from the prefill counts as cached on vLLM before 0.31."""
    reported = {"total_cached_tokens": 1_999_600, "total_input_tokens": 2_000_000}
    assert cached_share(run(reported, cache_ratio=95), pd=True) == (0.95, "load")
    assert cached_share(run(reported, cache_ratio=95)) == (pytest.approx(0.9998), "requests")
    assert cached_share(run({"cache": {"hit_rate": 0.995}}, cache_ratio=95), pd=True) == (0.95, "load")
    believed = {"total_cached_tokens": 1_800_000, "total_input_tokens": 2_000_000}
    assert cached_share(run(believed, cache_ratio=95), pd=True) == (0.9, "requests")
    found = value_of(run(reported, snapshot=pools(3, 2), cache_ratio=95), {"prefill": 3, "decode": 2})
    assert found["rates"]["input_tpm"] == math.floor(round(RATES["input_tpm"] * 0.8 * 0.05, 6))


def test_the_share_that_was_reported_is_taken_off():
    found = value_of(run({**TOKENS, "total_cached_tokens": 200_000}), ONE)
    assert found["rates"]["input_tpm"] == 393_216
    assert found["shape"] == {"input_tokens": 4000, "output_tokens": 500, "cached": 0.5}
    assert found["cached_from"] == "requests"


def test_the_input_that_cannot_be_known():
    replayed = value_of(run(TOKENS, workload_type="agentic_replay", cache_ratio=0), ONE)
    assert replayed["rates"] == {"rpm": 192, "input_tpm": None, "output_tpm": 98_304}
    assert (replayed["input_unknown"], replayed["cached_from"]) == ("replayed", None)
    assert replayed["shape"] == {"input_tokens": 4000, "output_tokens": 500, "cached": None}
    assert value_of(run(workload_type="agentic_replay"), ONE)["shape"] is None

    all_cached = value_of(run(cache_ratio=100), ONE)
    assert (all_cached["rates"]["input_tpm"], all_cached["input_unknown"]) == (None, "cached")
    pd = value_of(run(snapshot=pools(3, 2)), {"prefill": 3, "decode": 2}, input_known=False)
    assert (pd["rates"], pd["input_unknown"]) == ({"rpm": 384, "input_tpm": None, "output_tpm": 196_608}, "pd")


def test_a_very_small_value_is_not_none():
    found = value_of(run(rates={"rpm": 1, "input_tpm": 30, "output_tpm": 0.5}), ONE)
    assert found["rates"] == {"rpm": 1, "input_tpm": 1, "output_tpm": 1}

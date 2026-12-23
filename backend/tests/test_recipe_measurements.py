"""The throughput a recipe's page shows: what passed validations measured with exactly its settings."""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api import recipe_validations as api
from app.api import serving_recipes
from app.api.serving_recipes import RecipeBody
from app.db.models.custom_benchmark_run import CustomBenchmarkRun
from app.db.models.custom_gpu_profile import CustomGpuProfile
from app.db.models.custom_k8s_cluster import CustomK8sCluster
from app.db.models.custom_llmd_release import CustomLlmdRelease
from app.db.models.custom_portal_settings import CustomPortalSettings
from app.db.models.custom_recipe_validation import CustomValidationAttempt, CustomValidationCandidate
from app.db.models.custom_serving_recipe import CustomServingRecipe
from app.services import llmd_features, recipe_measurements
from app.services import recipe_validations as service
from app.services.recipe_measurements import measured_throughput
from app.services.recipe_validation_marks import validation_marks
from app.services.validation_protocol import ValidationCreate
from tests.test_recipe_validations import db, protocol, user  # noqa: F401

START = datetime(2026, 12, 20, 9, tzinfo=UTC)
RATES = {"rpm": 480, "input_tpm": 1966080, "output_tpm": 245760}
WORKLOAD = {
    "workload_version": 2,
    "workload_type": "synthetic",
    "input_length_mode": "tokenizer",
    "random_input_len": 4096,
    "random_output_len": 512,
    "max_concurrency": 32,
    "cache_ratio": 90,
    "slo": {"ttft_ms": 2000, "tpot_ms": 100, "max_error_percent": 1, "min_slo_percent": 99},
}
RECIPE = {
    "name": "recipe",
    "hf_repo_id": "example/model",
    "image": "registry/engine:v1",  # a tag, not a digest
    "model_path": "/models/model",  # weights on a PVC
    "gpu_count": 2,
    "engine_args": {"tensor-parallel-size": 2},
    "env": {"API_KEY": "private-test-value"},
}


async def validated(  # a recipe, the job of a validation created from it and its passed candidate
    db, user, protocol, recipe=None, *, name="Validation", recipe_name="recipe", **fields  # noqa: F811
):
    if recipe is None:
        recipe = CustomServingRecipe(id=uuid4(), **RecipeBody(**{**RECIPE, "name": recipe_name, **fields}).model_dump())
        db.add(recipe)
    cluster = await db.scalar(select(CustomK8sCluster))
    if cluster is None:
        cluster = CustomK8sCluster(
            id=uuid4(), name="serving", context="test", namespace="serving-b", kubeconfig_encrypted="unused"
        )
        db.add(cluster)
    await db.flush()
    created = await api.create_validation(
        ValidationCreate(
            request_key=str(uuid4()), name=name, model_name="alias", cluster_id=str(cluster.id),
            candidates=[{"recipe_id": str(recipe.id)}], conditions=protocol,
        ),
        user,
        db,
    )
    job = await service.get_job(db, created["id"])
    candidate = await db.scalar(
        select(CustomValidationCandidate).where(CustomValidationCandidate.validation_id == job.id)
    )
    candidate.status = "passed"
    return recipe, job, candidate


def search(rates=RATES, *, confirmed=True, scope="endpoint", probes=None):
    failed_above = [{"target_rate": 16, "passed": False, "reasons": ["latency"]}]
    return {
        "scope": scope,
        "confirmed": confirmed,
        "stop_reason": "bracket_refined",
        "best": {"target_rate": 8, "repetitions": 3, "slo_rates": rates, "all_rates": rates},
        "probes": [{"target_rate": 8, "passed": True, "reasons": []}, *(failed_above if probes is None else probes)],
    }


async def measure(db, job, candidate, *, result=None, days=0, outcome="passed", status="succeeded",  # noqa: F811
                  workload=None):
    """One finished attempt of the candidate and its measurement."""
    numbers = (await db.scalars(
        select(CustomValidationAttempt.number).where(CustomValidationAttempt.candidate_id == candidate.id)
    )).all()
    attempt = CustomValidationAttempt(
        id=uuid4(), validation_id=job.id, candidate_id=candidate.id, number=len(numbers) + 1,
        purpose="compare", status="succeeded", state={"outcome": outcome} if outcome else {},
    )
    db.add(attempt)
    await db.flush()
    run = CustomBenchmarkRun(
        id=uuid4(), validation_id=job.id, validation_attempt_id=attempt.id, model_name="alias", tool="vllm_serving",
        kind="performance", params={**WORKLOAD, **(workload or {})}, status=status, created_by="admin",
        cluster_id=job.cluster_id, result={"capacity_search": search()} if result is None else result,
        created_at=START + timedelta(days=days), finished_at=START + timedelta(days=days, hours=1),
    )
    db.add(run)
    await db.flush()
    return run


async def shown(db, recipe):  # noqa: F811
    return (await measured_throughput(db, recipe))["measurements"]


async def test_a_tag_image_on_a_pvc_shows_what_its_validation_measured(db, user, protocol):  # noqa: F811
    recipe, job, candidate = await validated(db, user, protocol)
    run = await measure(db, job, candidate)
    answer = await measured_throughput(db, recipe)
    [entry] = answer["measurements"]
    assert entry == {
        "run_id": str(run.id),
        "measured_at": run.finished_at,
        "validation": {"id": str(job.id), "name": "Validation"},
        "rates": RATES,
        "scaling": None,
        "may_be_higher": False,
        "workload": {
            "workload_type": "synthetic", "input_length_mode": "tokenizer", "random_input_len": 4096,
            "random_output_len": 512, "max_concurrency": 32, "cache_ratio": 90, "ignore_eos": False,
            "scenario_id": None,
        },
        "slo": WORKLOAD["slo"],
        "pools": [{"role": "aggregated", "gpu_type": None, "gpu_count": 2, "replicas": 1, "gpu_differs": False}],
        "cluster_id": str(job.cluster_id),
        "llmd_release": {"id": str(job.llmd_release_id), "name": "llm-d-v0.9.0", "is_default": True},
    }
    assert answer["passed_without_search"] is None and answer["default_release"] == "llm-d-v0.9.0"


async def test_the_rates_stay_only_while_the_settings_are_the_measured_ones(db, user, protocol):  # noqa: F811
    recipe, job, candidate = await validated(db, user, protocol)
    await measure(db, job, candidate)
    recipe.name = "renamed"
    assert len(await shown(db, recipe)) == 1
    recipe.engine_args = {"tensor-parallel-size": 2, "max-model-len": 4096}
    assert await measured_throughput(db, recipe) == {
        "measurements": [], "passed_without_search": None, "default_release": "llm-d-v0.9.0",
    }
    recipe.engine_args = {"tensor-parallel-size": 2}
    assert len(await shown(db, recipe)) == 1


@pytest.mark.parametrize(
    "case",
    [
        {"result": {"capacity_search": search(confirmed=False)}},
        {"result": {"capacity_search": {**search(), "best": None}}},
        {"result": {"capacity_search": search({**RATES, "rpm": float("nan")})}},
        {"result": {"capacity_search": search({**RATES, "output_tpm": -1})}},
        {"result": {"capacity_search": search({**RATES, "input_tpm": "1966080"})}},
        {"result": {"capacity_search": search({"rpm": 480, "input_tpm": 1966080})}},
        {"outcome": "failed"},
        {"outcome": None},  # the final attempt is still running
        {"status": "failed"},
    ],
)
async def test_an_unproven_measurement_is_not_shown(db, user, protocol, case):  # noqa: F811
    recipe, job, candidate = await validated(db, user, protocol)
    await measure(db, job, candidate, **case)
    assert await shown(db, recipe) == []


async def test_a_failed_candidate_shows_nothing(db, user, protocol):  # noqa: F811
    recipe, job, candidate = await validated(db, user, protocol)
    await measure(db, job, candidate)
    candidate.status = "failed"  # its final measurement failed after the comparison passed
    assert await shown(db, recipe) == []


async def test_the_newest_measurement_stands_for_the_same_conditions(db, user, protocol):  # noqa: F811
    recipe, job, candidate = await validated(db, user, protocol)
    await measure(db, job, candidate, days=0)
    again, job_2, candidate_2 = await validated(db, user, protocol, recipe, name="Later")
    newest = await measure(db, job_2, candidate_2, days=2)
    await measure(db, job, candidate, days=1)
    candidate.status = "selected"  # winning an older validation does not make its numbers newer
    [entry] = await shown(db, recipe)
    assert entry["run_id"] == str(newest.id) and entry["validation"]["name"] == "Later"


async def test_every_different_condition_gets_its_own_entry(db, user, protocol):  # noqa: F811
    recipe, job, candidate = await validated(db, user, protocol)
    await measure(db, job, candidate, days=0, workload={"random_input_len": 1024})
    await measure(db, job, candidate, days=2, workload={"slo": {**WORKLOAD["slo"], "ttft_ms": 5000}})
    await measure(db, job, candidate, days=1)
    await measure(db, job, candidate, days=3, workload={
        "workload_type": "agentic_replay", "cache_ratio": 0,
        "scenario": {"id": "search_documents", "version": 1, "input_hash": "abc", "turns": [{"messages": []}]},
    })
    entries = await shown(db, recipe)
    conditions = [(e["workload"], e["slo"]["ttft_ms"]) for e in entries]
    assert [(work["random_input_len"], ttft, work["scenario_id"]) for work, ttft in conditions] == [
        (4096, 2000, "search_documents"), (4096, 5000, None), (4096, 2000, None), (1024, 2000, None),
    ]
    assert "turns" not in json.dumps(entries, default=str)


async def test_answers_forced_to_full_length_are_another_condition(db, user, protocol):  # noqa: F811
    recipe, job, candidate = await validated(db, user, protocol)
    await measure(db, job, candidate, workload={"ignore_eos": True})
    await measure(db, job, candidate, days=1)
    assert [entry["workload"]["ignore_eos"] for entry in await shown(db, recipe)] == [False, True]


async def test_another_gpu_than_the_recipe_names_is_pointed_out(db, user, protocol):  # noqa: F811
    for gpu in ("a100", "h100"):
        db.add(CustomGpuProfile(name=gpu, label_key="gpu", label_value=gpu))
    protocol["gpu_type"] = "h100"
    recipe, job, candidate = await validated(db, user, protocol, gpu_type="a100")
    await measure(db, job, candidate)
    assert (await validation_marks(db, [recipe]))[recipe.id]["outcome"] == "passed"  # the mark never compared it
    [entry] = await shown(db, recipe)
    assert entry["pools"][0]["gpu_type"] == "h100" and entry["pools"][0]["gpu_differs"] is True

    unnamed, job, candidate = await validated(db, user, protocol, recipe_name="any-gpu")
    await measure(db, job, candidate)
    [entry] = await shown(db, unnamed)
    assert entry["pools"][0]["gpu_type"] == "h100" and entry["pools"][0]["gpu_differs"] is False


async def test_a_pd_recipe_reports_both_pools_it_was_measured_with(db, user, protocol):  # noqa: F811
    recipe, job, candidate = await validated(
        db, user, protocol, serving_mode="pd", gpu_count=1, engine_args={},
        pd_config={"prefill": {"replicas": 3}, "decode": {"replicas": 2, "gpu_count": 2}},
    )
    await measure(db, job, candidate)
    [entry] = await shown(db, recipe)
    assert [(p["role"], p["gpu_count"], p["replicas"]) for p in entry["pools"]] == [("prefill", 1, 3), ("decode", 2, 2)]


async def add_release(db, name, *, is_default=False):  # noqa: F811
    """Another release with the settings of the one the db fixture has."""
    known = await db.scalar(select(CustomLlmdRelease))
    own = ("id", "name", "is_default")
    fields = {c.name: getattr(known, c.name) for c in known.__table__.columns if c.name not in own}
    release = CustomLlmdRelease(id=uuid4(), name=name, is_default=is_default, **fields)
    db.add(release)
    await db.flush()
    return release


async def test_every_release_keeps_its_own_newest_measurement(db, user, protocol):  # noqa: F811
    recipe, job, candidate = await validated(db, user, protocol)
    await measure(db, job, candidate, days=0)
    newest = await measure(db, job, candidate, days=1)
    trial = await add_release(db, "llm-d-v1.0.0")
    _, trial_job, trial_candidate = await validated(db, user, protocol, recipe, name="Trial")
    trial_job.llmd_release_id = trial.id
    result = {"capacity_search": search({**RATES, "rpm": 60})}
    slow = await measure(db, trial_job, trial_candidate, days=2, result=result)
    _, old_job, old_candidate = await validated(db, user, protocol, recipe, name="Before releases")
    old_job.llmd_release_id = None
    unknown = await measure(db, old_job, old_candidate, days=-9)
    entries = await shown(db, recipe)
    assert [(e["run_id"], (e["llmd_release"] or {}).get("name")) for e in entries] == [
        (str(slow.id), "llm-d-v1.0.0"), (str(newest.id), "llm-d-v0.9.0"), (str(unknown.id), None),
    ]


async def test_an_exact_measurement_hides_a_scaled_one_of_its_own_release_only(db, user, protocol):  # noqa: F811
    recipe, scaled = await pd_measured(db, user, protocol, measured=(2, 1), now=(4, 2))
    trial = await add_release(db, "llm-d-v1.0.0")
    _, job, candidate = await validated(db, user, protocol, recipe, name="Trial at 4 and 2")
    job.llmd_release_id = trial.id
    exact = await measure(db, job, candidate, days=1)
    entries = await shown(db, recipe)
    assert [(e["run_id"], bool(e["scaling"])) for e in entries] == [(str(exact.id), False), (str(scaled.id), True)]


async def test_the_release_measured_on_is_compared_with_the_default(db, user, protocol):  # noqa: F811
    recipe, job, candidate = await validated(db, user, protocol)
    await measure(db, job, candidate)
    old = await db.scalar(select(CustomLlmdRelease))
    old.is_default = False
    await add_release(db, "llm-d-v1.0.0", is_default=True)
    answer = await measured_throughput(db, recipe)
    assert answer["default_release"] == "llm-d-v1.0.0"
    assert answer["measurements"][0]["llmd_release"] == {"id": str(old.id), "name": "llm-d-v0.9.0", "is_default": False}

    job.llmd_release_id = None  # a validation from before releases existed
    assert (await shown(db, recipe))[0]["llmd_release"] is None


async def test_a_missing_default_release_does_not_hide_the_measurement(db, user, protocol):  # noqa: F811
    recipe, job, candidate = await validated(db, user, protocol)
    await measure(db, job, candidate)
    (await db.scalar(select(CustomLlmdRelease))).is_default = False
    await db.flush()
    answer = await measured_throughput(db, recipe)
    assert answer["default_release"] is None and len(answer["measurements"]) == 1


@pytest.mark.parametrize(
    "above, expected",
    [
        ([], True),  # stopped at the offered-rate ceiling
        ([{"target_rate": 16, "passed": False, "reasons": ["runner_delay", "arrival_rate"]}], True),
        ([{"target_rate": 16, "passed": False, "reasons": ["latency", "runner_delay"]}], False),
        ([{"target_rate": 16, "passed": False, "reasons": ["errors"]}], False),
        ([{"target_rate": 4, "passed": False, "reasons": ["latency"]}], True),  # failed below, not above
    ],
)
async def test_a_search_that_never_overloaded_the_server_may_be_higher(  # noqa: F811
    db, user, protocol, above, expected  # noqa: F811
):
    recipe, job, candidate = await validated(db, user, protocol)
    await measure(db, job, candidate, result={"capacity_search": search(probes=above)})
    assert (await shown(db, recipe))[0]["may_be_higher"] is expected


async def test_passing_without_a_capacity_search_is_told_apart(db, user, protocol):  # noqa: F811
    recipe, job, candidate = await validated(db, user, protocol, name="Fixed load")
    await measure(db, job, candidate, result={"metrics": {"output_throughput": 100}})
    answer = await measured_throughput(db, recipe)
    assert answer["measurements"] == []
    assert answer["passed_without_search"] == {"id": str(job.id), "name": "Fixed load"}


async def test_the_endpoint_answers_without_the_recipes_secrets(db, user, protocol):  # noqa: F811
    recipe, job, candidate = await validated(db, user, protocol)
    await measure(db, job, candidate)
    answer = await serving_recipes.recipe_measured_throughput(recipe.id, user, db)
    assert len(answer["measurements"]) == 1
    assert "private-test-value" not in json.dumps(answer, default=str)
    with pytest.raises(HTTPException) as error:
        await serving_recipes.recipe_measured_throughput(uuid4(), user, db)
    assert error.value.status_code == 404


def pools(prefill, decode):
    return {"prefill": {"replicas": prefill}, "decode": {"replicas": decode, "gpu_count": 2}}


async def pd_measured(db, user, protocol, *, measured=(3, 2), now=(6, 4), rates=RATES, **fields):  # noqa: F811
    """A P/D recipe measured at some pool counts and edited to others since."""
    recipe, job, candidate = await validated(
        db, user, protocol, serving_mode="pd", gpu_count=1, engine_args={}, pd_config=pools(*measured), **fields
    )
    run = await measure(db, job, candidate, result={"capacity_search": search(rates)})
    edited = {**RECIPE, "engine_args": {}, "serving_mode": "pd", "pd_config": pools(*now)}
    recipe.pd_config = RecipeBody(**edited).pd_config
    return recipe, run


async def test_a_pd_recipe_with_other_pool_counts_shows_the_scaled_measurement(db, user, protocol):  # noqa: F811
    recipe, run = await pd_measured(db, user, protocol)
    [entry] = await shown(db, recipe)
    assert entry["run_id"] == str(run.id)
    assert entry["rates"] == {"rpm": 960, "input_tpm": 3932160, "output_tpm": 491520}
    assert entry["scaling"] == {
        "measured": {"prefill": 3, "decode": 2}, "current": {"prefill": 6, "decode": 4}, "limiting": None,
        "affinity": True, "discount_percent": 0, "factor": 2, "measured_rates": RATES,
    }
    assert [pool["replicas"] for pool in entry["pools"]] == [3, 2]  # the pools stay the measured ones
    assert await validation_marks(db, [recipe]) == {}


async def test_the_pool_that_grew_least_decides_when_the_ratio_changed(db, user, protocol):  # noqa: F811
    recipe, _ = await pd_measured(db, user, protocol, now=(6, 2), rates={**RATES, "rpm": 480.5})
    [entry] = await shown(db, recipe)
    assert entry["rates"]["rpm"] == 480
    assert (entry["scaling"]["limiting"], entry["scaling"]["factor"]) == ("decode", 1)
    assert entry["scaling"]["measured_rates"]["rpm"] == 480.5


async def test_growing_without_prefix_routing_takes_the_portals_discount(db, user, protocol):  # noqa: F811
    router = llmd_features.default_router("pd", "router-v0.9")
    router["features"].pop("prefix_affinity")
    recipe, _ = await pd_measured(db, user, protocol, router=router)
    [entry] = await shown(db, recipe)
    assert (entry["scaling"]["discount_percent"], entry["rates"]["rpm"]) == (20, 768)
    db.add(CustomPortalSettings(key="capacity_no_affinity_discount_percent", value="50"))
    await db.flush()
    answer = await serving_recipes.recipe_measured_throughput(recipe.id, user, db)
    assert answer["measurements"][0]["rates"]["rpm"] == 480


async def test_any_other_change_next_to_the_counts_hides_the_measurement(db, user, protocol):  # noqa: F811
    recipe, _ = await pd_measured(db, user, protocol)
    config = recipe.pd_config
    recipe.pd_config = {**config, "decode": {**config["decode"], "gpu_count": 4}}
    assert await shown(db, recipe) == []
    recipe.pd_config = config
    recipe.image = "registry/engine:v2"
    assert await shown(db, recipe) == []
    recipe.image = RECIPE["image"]
    assert len(await shown(db, recipe)) == 1


async def test_counts_the_rule_cannot_compare_show_nothing(db, user, protocol, monkeypatch):  # noqa: F811
    recipe, _ = await pd_measured(db, user, protocol)
    monkeypatch.setattr(recipe_measurements, "replica_scaling", lambda *args, **kwargs: None)
    assert await shown(db, recipe) == []


async def test_a_measurement_at_todays_counts_hides_the_scaled_one(db, user, protocol):  # noqa: F811
    recipe, _ = await pd_measured(db, user, protocol, measured=(2, 1), now=(4, 2))
    _, job, candidate = await validated(db, user, protocol, recipe, name="At 4 and 2")
    exact = await measure(db, job, candidate, days=-5)  # older, and still the one that was really measured
    other = await measure(db, job, candidate, days=-6, workload={"random_input_len": 1024})
    entries = await shown(db, recipe)
    assert [(e["run_id"], e["scaling"]) for e in entries] == [(str(exact.id), None), (str(other.id), None)]


async def test_scaled_measurements_follow_the_exact_ones(db, user, protocol):  # noqa: F811
    recipe, scaled = await pd_measured(db, user, protocol, measured=(2, 1), now=(4, 2))
    _, job, candidate = await validated(db, user, protocol, recipe, name="At 4 and 2")
    exact = await measure(db, job, candidate, days=-5, workload={"random_input_len": 1024})
    entries = await shown(db, recipe)
    assert [(e["run_id"], bool(e["scaling"])) for e in entries] == [(str(exact.id), False), (str(scaled.id), True)]

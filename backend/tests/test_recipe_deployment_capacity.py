"""A deployment made from a validated recipe is given what the validation measured, by its replica counts."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from sqlalchemy import select

import app.db.models.custom_portal_settings  # noqa: F401  (the db fixture creates its table)
from app.api import model_demand, recipe_validations
from app.api import model_deployments as md
from app.api.recipe_deployment import DeployTarget, deploy_body
from app.api.serving_recipes import RecipeBody, _serialize
from app.db.models.custom_k8s_cluster import CustomK8sCluster
from app.db.models.custom_llmd_release import CustomLlmdRelease
from app.db.models.custom_recipe_validation import CustomValidationAttempt, CustomValidationCandidate
from app.db.models.custom_serving_recipe import CustomServingRecipe
from app.services import aggregated_router, crypto, pd_serving
from app.services import recipe_validations as service
from app.services import validation_runtime as runtime
from app.services.model_demand import Consumer
from app.services.validation_protocol import ValidationCreate
from tests.test_recipe_validations import db, protocol, user  # noqa: F401

START = datetime(2026, 12, 20, 9, tzinfo=UTC)
RATES = {"rpm": 480, "input_tpm": 1_966_080, "output_tpm": 245_760}
WORKLOAD = {
    "workload_version": 2, "workload_type": "synthetic", "input_length_mode": "tokenizer",
    "random_input_len": 4096, "random_output_len": 512, "max_concurrency": 32, "cache_ratio": 90,
    "slo": {"ttft_ms": 2000, "tpot_ms": 100, "max_error_percent": 1, "min_slo_percent": 99},
}
RECIPE = {
    "name": "recipe", "hf_repo_id": "example/model", "image": "registry/engine:v1", "model_path": "/models/model",
    "gpu_count": 1, "engine_args": {"tensor-parallel-size": 1}, "env": {"API_KEY": "private-test-value"},
}
PD = {"serving_mode": "pd", "pd_config": {"prefill": {"replicas": 3}, "decode": {"replicas": 2}}}
ASSETS = {
    index: {"image": "registry/engine@sha256:" + digest * 64, "revision": digest * 40, "tokenizer_revision": None}
    for index, digest in (("0", "a"), ("1", "a"))
}


def search(**changes):
    # A candidate is measured through its own llm-d router, which the runner calls the endpoint.
    return {"scope": "endpoint", "confirmed": True, "best": {"slo_rates": RATES, "repetitions": 3}, **changes}


async def add_recipe(db, **fields):  # noqa: F811
    recipe = CustomServingRecipe(id=uuid4(), **RecipeBody(**{**RECIPE, **fields}).model_dump())
    db.add(recipe)
    await db.flush()
    return recipe


async def add_cluster(db, name="serving"):  # noqa: F811
    cluster = CustomK8sCluster(
        id=uuid4(), name=name, context="test", namespace="serving-b", kubeconfig_encrypted="unused"
    )
    db.add(cluster)
    await db.flush()
    return cluster


async def validate(  # a finished validation of the recipe: what its passed attempt deployed and measured
    db, user, protocol, recipe, cluster, *, result=None, outcome="passed", days=0, **conditions  # noqa: F811
):
    created = await recipe_validations.create_validation(
        ValidationCreate(
            request_key=str(uuid4()), name="Validation", model_name="alias", cluster_id=str(cluster.id),
            candidates=[{"recipe_id": str(recipe.id)}], conditions={**protocol, "gpu_limit": 64, **conditions},
        ),
        user, db,
    )
    job = await service.get_job(db, created["id"])
    candidate = await db.scalar(select(CustomValidationCandidate).where(
        CustomValidationCandidate.validation_id == job.id
    ))
    attempt = CustomValidationAttempt(
        id=uuid4(), validation_id=job.id, candidate_id=candidate.id, number=1, purpose="compare",
        status="succeeded", state={},
    )
    db.add(attempt)
    await db.flush()
    measured = await runtime.prepare(db, job, candidate, attempt)
    runtime.apply_pins(measured, ASSETS)
    run = await runtime.prepare_benchmark(
        db, job, candidate, attempt, measured, "capacity-search", {**WORKLOAD, "capacity_search": {"max_rate": 16}}
    )
    run.status, run.result = "succeeded", {"capacity_search": result or search()}
    run.created_at = START + timedelta(days=days)
    attempt.state = {"assets": ASSETS, "outcome": outcome}
    candidate.status = "passed" if outcome == "passed" else "failed"
    measured.validation_state, measured.status, measured.ready_replicas = "retired", "Stopped", 0
    await db.flush()
    return job, candidate, attempt, measured, run


def ready(dep):
    """Every pod the row asks for is up, as the reconciler records it."""
    dep.status, dep.ready_replicas = "Ready", dep.replicas
    if pd_serving.is_pd(dep):
        counts = {role: pd_serving.role_view(dep, role).replicas for role in pd_serving.ROLES}
        dep.ready_replicas = counts["decode"]
        dep.pd_status = {role: {"ready": n, "desired": n, "status": "Ready"} for role, n in counts.items()}


def scale(dep, **pools):
    """Scaling P/D pools from the portal changes only their counts."""
    dep.pd_config = {**dep.pd_config, **{role: {**dep.pd_config[role], "replicas": n} for role, n in pools.items()}}


async def deploy(db, user, recipe, cluster, **target):  # noqa: F811
    """What the deploy dialog does, short of applying it."""
    body = deploy_body(_serialize(recipe), DeployTarget(
        **{"model_name": f"prod-{uuid4().hex[:8]}", "ingress_host": "prod.example", **target},
        cluster_id=cluster.id, namespace="production",
    ))
    dep = await md.prepare_deployment(db, body, user)
    if aggregated_router.enabled(dep):
        await aggregated_router.prepare(db, dep)
    else:
        dep.router_stack_id, dep.router_stack_created = uuid4(), True
    ready(dep)
    await db.flush()
    return dep


async def capacity(db, user, dep):  # noqa: F811
    one = await md.deployment_capacity(dep.id, user, db)
    listed = (await md.list_deployment_capacity(user, db))["items"]
    assert listed[str(dep.id)] == one
    return one


async def test_replicas_multiply_what_the_recipe_measured(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    *_, measured, run = await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster, replicas=4)
    out = await capacity(db, user, dep)
    assert out["status"] == "scaled" and out["source"] == "recipe" and out["run_id"] == str(run.id)
    assert out["measured_rates"] == RATES
    assert out["rates"] == {"rpm": 1920, "input_tpm": 7_864_320, "output_tpm": 983_040}
    assert out["scaling"] == {
        "measured": {"aggregated": 1}, "current": {"aggregated": 4}, "limiting": None,
        "affinity": True, "discount_percent": 0, "factor": 4,
    }
    assert out["workload"] == {
        "workload_type": "synthetic", "input_length_mode": "tokenizer", "random_input_len": 4096,
        "random_output_len": 512, "max_concurrency": 32, "cache_ratio": 90,
    }
    assert out["llmd_release"] is None
    assert "private-test-value" not in json.dumps(out)
    assert str(measured.id) not in (await md.list_deployment_capacity(user, db))["items"]


async def test_the_measured_count_is_not_a_scaled_value(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    await validate(db, user, protocol, recipe, cluster)
    out = await capacity(db, user, await deploy(db, user, recipe, cluster, replicas=1))
    assert (out["status"], out["source"], out["scaling"]) == ("valid", "recipe", None)
    assert out["rates"] == RATES


async def test_growing_a_recipe_without_prefix_routing_is_discounted(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db, router={"features": {"load_balance": {}}}), await add_cluster(db)
    await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster, replicas=4)
    out = await capacity(db, user, dep)
    assert out["rates"]["rpm"] == 1536 and out["scaling"]["discount_percent"] == 20
    assert out["scaling"]["affinity"] is False


async def test_a_deployment_still_waiting_for_its_router_has_no_prefix_routing(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster, replicas=4)
    dep.router_cutover_pending = True
    assert (await capacity(db, user, dep))["scaling"]["affinity"] is False


CHANGES = {
    "image": "registry/engine:v2",
    "model_path": "/models/other",
    "engine_args": {"tensor-parallel-size": 1, "max-num-seqs": 8},
    "vllm_extra_args": ["--enable-chunked-prefill"],
    "env": {"API_KEY": "other"},
    "gpu_type": "A100",
    "gpu_count": 2,
    "memory_limit": "1Gi",
    "node_selector": {"pool": "slow"},
    "runtime": {"host_ipc": True},
    "router": {"features": {"load_balance": {}}},
    "live_changes": {"main": {"image": {"portal": "a", "cluster": "b"}}},
}


@pytest.mark.parametrize("field", CHANGES)
async def test_a_deployment_that_differs_from_what_was_measured_gets_no_value(db, user, protocol, field):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster, replicas=4)
    setattr(dep, field, CHANGES[field])
    out = await capacity(db, user, dep)
    assert (out["status"], out["reason"], out["rates"]) == ("stale", "config_changed", None)


async def test_editing_the_recipe_later_leaves_its_deployments_measured(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    await validate(db, user, protocol, recipe, cluster)
    before = await deploy(db, user, recipe, cluster, replicas=2)
    recipe.image = "registry/engine:v2"
    after = await deploy(db, user, recipe, cluster, replicas=2)
    assert (await capacity(db, user, before))["rates"]["rpm"] == 960
    assert (await capacity(db, user, after))["reason"] == "config_changed"


@pytest.mark.parametrize("fields", [{}, PD], ids=["aggregated", "pd"])
async def test_an_air_gapped_validation_counts(db, user, protocol, fields):  # noqa: F811
    recipe, cluster = await add_recipe(db, **fields), await add_cluster(db)
    await validate(db, user, protocol, recipe, cluster, airgap=True)
    assert (await capacity(db, user, await deploy(db, user, recipe, cluster)))["rates"] == RATES


@pytest.mark.parametrize("airgap", [False, True])
@pytest.mark.parametrize("fields", [{}, PD], ids=["aggregated", "pd"])
async def test_a_recipe_saved_with_the_pins_of_the_measurement_counts(  # noqa: F811
    db, user, protocol, fields, airgap  # noqa: F811
):
    source, cluster = await add_recipe(db, **fields), await add_cluster(db)
    job, candidate, _, measured, _ = await validate(db, user, protocol, source, cluster, airgap=airgap)
    await service.save_search_winner(db, job, candidate, measured)
    saved = await db.get(CustomServingRecipe, measured.recipe_id)
    assert saved.id != source.id
    for recipe in (saved, source):
        out = await capacity(db, user, await deploy(db, user, recipe, cluster))
        assert (out["status"], out["rates"]) == ("valid", RATES)


@pytest.mark.parametrize(
    ("prefill", "decode", "status", "rpm", "limiting"),
    [
        (6, 4, "scaled", 960, None),
        (6, 2, "scaled", 480, "decode"),
        (4, 3, "scaled", 640, "prefill"),
        (3, 2, "valid", 480, None),
    ],
)
async def test_disaggregated_pools_scale_by_the_one_that_grew_least(  # noqa: F811
    db, user, protocol, prefill, decode, status, rpm, limiting  # noqa: F811
):
    recipe, cluster = await add_recipe(db, **PD), await add_cluster(db)
    await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster, prefill_replicas=prefill, decode_replicas=decode)
    out = await capacity(db, user, dep)
    assert (out["status"], out["rates"]["rpm"], out["measured_rates"]["rpm"]) == (status, rpm, 480)
    if out["scaling"]:
        assert out["scaling"]["measured"] == {"prefill": 3, "decode": 2}
        assert out["scaling"]["current"] == {"prefill": prefill, "decode": decode}
        assert out["scaling"]["limiting"] == limiting


async def test_a_scaled_pool_counts_once_its_pods_are_up(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db, **PD), await add_cluster(db)
    await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster)
    # Scaling stores the new count at once; the status follows on the reconciler's next pass.
    scale(dep, prefill=6, decode=4)
    assert (await capacity(db, user, dep))["reason"] == "not_ready"
    ready(dep)
    assert (await capacity(db, user, dep))["rates"]["rpm"] == 960


async def test_a_stopped_or_starting_deployment_is_not_ready(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster, replicas=4)
    dep.ready_replicas = 3
    assert (await capacity(db, user, dep))["reason"] == "not_ready"
    dep.replicas, dep.ready_replicas, dep.status = 0, 0, "Stopped"
    assert (await capacity(db, user, dep))["reason"] == "not_ready"


@pytest.mark.parametrize("fields", [{}, PD], ids=["aggregated", "pd"])
async def test_a_router_that_is_not_there_as_configured_gives_no_value(db, user, protocol, fields):  # noqa: F811
    recipe, cluster = await add_recipe(db, **fields), await add_cluster(db)
    await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster)
    # The cluster keeps the earlier router when applying the edited one fails.
    dep.router_apply_error = "Argo CD refused the application"
    assert (await capacity(db, user, dep))["reason"] == "not_ready"
    dep.router_apply_error = None
    assert (await capacity(db, user, dep))["status"] == "valid"
    dep.router_stack_id, dep.router_stack_created = None, False  # creating it failed
    assert (await capacity(db, user, dep))["reason"] == "not_ready"


async def test_another_cluster_is_not_the_measured_hardware(db, user, protocol):  # noqa: F811
    recipe, cluster, other = await add_recipe(db), await add_cluster(db), await add_cluster(db, "other")
    await validate(db, user, protocol, recipe, cluster)
    out = await capacity(db, user, await deploy(db, user, recipe, other, replicas=1))
    assert (out["status"], out["reason"]) == ("stale", "other_cluster")


async def test_a_router_the_deployment_did_not_create_may_carry_other_models(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db, **PD), await add_cluster(db)
    await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster)
    dep.router_stack_created = False
    assert (await capacity(db, user, dep))["reason"] == "shared_router"


async def test_only_a_confirmed_search_of_a_passed_attempt_counts(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    await validate(db, user, protocol, recipe, cluster, outcome="failed")
    dep = await deploy(db, user, recipe, cluster, replicas=1)
    assert (await capacity(db, user, dep))["status"] == "none"
    await validate(db, user, protocol, recipe, cluster, result=search(confirmed=False), days=1)
    assert (await capacity(db, user, dep))["reason"] == "unconfirmed"


async def test_the_newest_matching_measurement_wins(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    *_, old = await validate(db, user, protocol, recipe, cluster)
    faster = {"slo_rates": {**RATES, "rpm": 500}}
    *_, new = await validate(db, user, protocol, recipe, cluster, result=search(best=faster), days=1)
    dep = await deploy(db, user, recipe, cluster, replicas=2)
    assert (await capacity(db, user, dep))["run_id"] == str(new.id)
    # A newer measurement of other settings does not hide the one that still describes the deployment.
    recipe.image = "registry/engine:v2"
    await validate(db, user, protocol, recipe, cluster, days=2)
    assert (await capacity(db, user, dep))["run_id"] == str(new.id)


async def test_the_reason_is_of_the_measurement_that_describes_the_deployment(db, user, protocol):  # noqa: F811
    recipe, cluster, other = await add_recipe(db), await add_cluster(db), await add_cluster(db, "other")
    *_, run = await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster, replicas=2)
    dep.ready_replicas = 1
    await validate(db, user, protocol, recipe, other, days=1)
    recipe.image = "registry/engine:v2"
    await validate(db, user, protocol, recipe, cluster, days=2)
    out = await capacity(db, user, dep)
    assert (out["status"], out["reason"], out["run_id"]) == ("stale", "not_ready", str(run.id))


async def test_many_newer_validations_of_other_settings_do_not_hide_the_match(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    *_, run = await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster, replicas=2)
    recipe.image = "registry/engine:v2"
    for day in range(1, 22):
        await validate(db, user, protocol, recipe, cluster, days=day)
    assert (await capacity(db, user, dep))["run_id"] == str(run.id)


async def test_a_validation_encrypted_with_an_earlier_key_is_passed_over(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    _, candidate, *_ = await validate(db, user, protocol, recipe, cluster)
    candidate.snapshot_encrypted = Fernet(Fernet.generate_key()).encrypt(b"{}").decode()
    out = await capacity(db, user, await deploy(db, user, recipe, cluster, replicas=1))
    assert (out["status"], out["reason"]) == ("stale", "config_changed")


@pytest.mark.parametrize("published", [False, True])
async def test_other_llmd_image_tags_of_the_same_release_are_named(db, user, protocol, published):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    *_, measured, _ = await validate(db, user, protocol, recipe, cluster)
    dep = measured if published else await deploy(db, user, recipe, cluster, replicas=1)
    if published:
        measured.validation_state = "published"
        ready(measured)
    assert (await capacity(db, user, dep))["llmd_release"] is None
    dep.llmd_image_tags = {**dep.llmd_image_tags, "epp": "v0.0.1-custom"}
    out = await capacity(db, user, dep)
    assert out["status"] == "valid"
    assert out["llmd_release"] == {"measured": "llm-d-v0.9.0", "current": "llm-d-v0.9.0"}


async def test_another_llmd_release_is_named_not_refused(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster, replicas=2)
    current = await db.get(CustomLlmdRelease, dep.llmd_release_id)
    columns = {c.name: getattr(current, c.name) for c in current.__table__.columns}
    release = CustomLlmdRelease(**{**columns, "id": uuid4(), "name": "llm-d-v0.9.1", "is_default": False})
    db.add(release)
    await db.flush()
    dep.llmd_release_id = release.id
    out = await capacity(db, user, dep)
    assert out["rates"]["rpm"] == 960
    assert out["llmd_release"] == {"measured": "llm-d-v0.9.0", "current": "llm-d-v0.9.1"}


async def test_a_deployment_from_before_llmd_releases_has_no_release_to_compare(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster, replicas=2)
    dep.llmd_release_id = dep.llmd_image_tags = dep.router_stack_id = None
    out = await capacity(db, user, dep)
    assert out["llmd_release"] is None and out["scaling"]["affinity"] is False


async def test_a_published_deployment_keeps_its_value_when_its_pools_are_scaled(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db, **PD), await add_cluster(db)
    *_, published, run = await validate(db, user, protocol, recipe, cluster)
    published.validation_state = "published"
    ready(published)
    out = await capacity(db, user, published)
    assert (out["status"], out["source"], out["run_id"]) == ("valid", "deployment", str(run.id))
    scale(published, prefill=6, decode=4)
    ready(published)
    out = await capacity(db, user, published)
    assert (out["status"], out["source"], out["rates"]["rpm"]) == ("scaled", "deployment", 960)


async def test_an_edited_published_deployment_lends_no_value_to_the_others(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    *_, published, _ = await validate(db, user, protocol, recipe, cluster)
    published.validation_state, published.image = "published", "registry/engine:v2"
    ready(published)
    assert (await capacity(db, user, published))["reason"] == "config_changed"
    dep = await deploy(db, user, recipe, cluster, replicas=2)
    assert (await capacity(db, user, dep))["rates"]["rpm"] == 960
    dep.image = "registry/engine:v2"
    assert (await capacity(db, user, dep))["reason"] == "config_changed"


async def test_a_validation_from_before_llmd_releases_is_passed_over(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    _, candidate, *_ = await validate(db, user, protocol, recipe, cluster)
    snapshot = service.unpack(candidate)
    snapshot["deployment"]["aggregated_router"] = None
    candidate.snapshot_encrypted = crypto.encrypt(json.dumps(snapshot))
    out = await capacity(db, user, await deploy(db, user, recipe, cluster, replicas=1))
    assert (out["status"], out["reason"]) == ("stale", "config_changed")


async def test_opening_the_screens_never_reaches_the_cluster(db, user, protocol, monkeypatch):  # noqa: F811
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster, replicas=4)
    k8s = AsyncMock(side_effect=AssertionError("a screen read the cluster"))
    monkeypatch.setattr(md, "k8s_for_cluster", k8s)
    assert (await capacity(db, user, dep))["status"] == "scaled"
    k8s.assert_not_called()


def proxy_with(*connections):
    """LiteLLM as it answers for the connections it has now: (alias, API base)."""
    return SimpleNamespace(get_model_info=AsyncMock(return_value=[
        {"model_name": alias, "litellm_params": {"api_base": base, "model": "hosted_vllm//models/model"}}
        for alias, base in connections
    ]))


async def test_the_limit_proposal_offers_each_deployment_of_a_validated_recipe(  # noqa: F811
    db, user, protocol, monkeypatch  # noqa: F811
):
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    *_, run = await validate(db, user, protocol, recipe, cluster)
    small = await deploy(db, user, recipe, cluster, replicas=2, ingress_host="small.example")
    big = await deploy(db, user, recipe, cluster, replicas=4, ingress_host="big.example")
    litellm = proxy_with(("small", "https://small.example/v1"), ("big", "https://big.example/v1"))
    page = await model_demand.baselines(0, user, db, litellm)
    items = {item["deployment_id"]: item for item in page["items"]}
    assert page["next_offset"] is None and len(page["items"]) == 2
    for dep, alias, rpm in ((small, "small", 960), (big, "big", 1920)):
        item = items[dep.id]
        assert (item["id"], item["aliases"]) == (run.id, [alias])
        assert (item["rates"]["rpm"], item["measured_rates"]["rpm"]) == (rpm, 480)
    assert items[big.id]["scaling"]["current"] == {"aggregated": 4} and items[big.id]["source"] == "recipe"
    assert items[big.id]["workload"]["random_input_len"] == 4096 and items[big.id]["repetitions"] == 3
    assert "private-test-value" not in json.dumps(page, default=str)

    consumer = {"scope": "team", "subject": "A", "source": "submitted"}
    monkeypatch.setattr(model_demand, "forecasts", AsyncMock(return_value=[{"rates": RATES}]))
    monkeypatch.setattr(model_demand, "token_accounting", AsyncMock(return_value="total"))
    monkeypatch.setattr(model_demand, "live_limits", AsyncMock(return_value={}))
    for dep, alias, rpm in ((small, "small", 960), (big, "big", 1920)):
        body = model_demand.Simulation(
            run_id=run.id, deployment_id=dep.id, consumers=[Consumer(**consumer, model=alias)], reserve_percent=0
        )
        out = await model_demand.simulate(body, user, db, None, litellm)
        assert out["baseline"]["deployment_id"] == dep.id and out["available"]["rpm"] == rpm
    small.image = "registry/engine:v2"
    body = model_demand.Simulation(
        run_id=run.id, deployment_id=small.id, consumers=[Consumer(**consumer, model="small")]
    )
    with pytest.raises(HTTPException) as refused:
        await model_demand.simulate(body, user, db, None, litellm)
    assert refused.value.status_code == 409


async def test_the_limit_proposal_knows_a_disaggregated_deployment_by_its_router(db, user, protocol):  # noqa: F811
    recipe, cluster = await add_recipe(db, **PD), await add_cluster(db)
    await validate(db, user, protocol, recipe, cluster)
    dep = await deploy(db, user, recipe, cluster, prefill_replicas=6, decode_replicas=4)
    dep.ingress_path = "/models"  # the router's host serves P/D at its root
    [item] = (await model_demand.baselines(0, user, db, proxy_with(("pd", "https://prod.example/v1"))))["items"]
    assert (item["aliases"], item["rates"]["rpm"]) == (["pd"], 960)
    assert item["scaling"]["measured"] == {"prefill": 3, "decode": 2}


async def test_the_limit_proposal_pages_over_measurements(db, user, protocol, monkeypatch):  # noqa: F811
    monkeypatch.setattr(model_demand, "PAGE", 1)
    recipe, cluster = await add_recipe(db), await add_cluster(db)
    dep = await deploy(db, user, recipe, cluster, replicas=2)
    litellm = proxy_with(("prod", "https://prod.example/v1"))
    assert await model_demand.baselines(0, user, db, litellm) == {"items": [], "next_offset": None}
    litellm.get_model_info.assert_not_awaited()
    runs = [(await validate(db, user, protocol, recipe, cluster, days=day))[-1] for day in (0, 1)]
    first = await model_demand.baselines(0, user, db, litellm)
    second = await model_demand.baselines(first["next_offset"], user, db, litellm)
    assert [(i["id"], i["deployment_id"]) for i in first["items"] + second["items"]] == [
        (run.id, dep.id) for run in reversed(runs)
    ]
    assert second["next_offset"] is None

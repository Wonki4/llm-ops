"""Operator and MCP deploys use the default llm-d release; a recipe validation records its own release."""

from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api import recipe_deployment
from app.api import recipe_validations as api
from app.api.recipe_deployment import DeployTarget
from app.api.serving_recipes import RecipeBody
from app.db.models.custom_llmd_release import CustomLlmdRelease
from app.db.models.custom_llmd_stack import CustomLlmdStack
from app.db.models.custom_model_deployment import CustomModelDeployment
from app.db.models.custom_recipe_validation import CustomValidationAttempt, CustomValidationCandidate
from app.jobs.reconcile_recipe_validations import tick
from app.main import app
from app.services import llmd_releases
from app.services import recipe_validations as service
from app.services.recipe_validation_marks import validation_marks
from app.services.serving_access import serving_scopes
from app.services.validation_protocol import CandidateAdd, ValidationConditions, ValidationCreate
from tests.test_deploy_llmd_release import _register, k8s_mock  # noqa: F401  (autouse fixture)
from tests.test_deployment_reapply import _recipe
from tests.test_recipe_validations import create_job, db, protocol, user  # noqa: F401
from tests.test_serving_access import scope

RID = "11111111-1111-4111-8111-111111111111"
OPERATOR_BODY = {"cluster_id": None, "namespace": "team-dev", "recipe_id": RID, "model_name": "team-model"}


def _v10_release(**kw) -> CustomLlmdRelease:
    base = dict(
        name="llm-d-v1.0.0", chart_repo="oci://ghcr.io/llm-d/charts", chart_name="llm-d-router-standalone",
        chart_version="v1.0.0", feature_set="router-v1", epp_registry="ghcr.io",
        epp_repository="llm-d/llm-d-router-endpoint-picker", epp_tag="v1.0.0",
        envoy_repository="docker.io/envoyproxy/envoy", envoy_tag="distroless-v1.40.2",
        sidecar_repository="ghcr.io/llm-d/llm-d-router-disagg-sidecar", sidecar_tag="v1.0.0",
        sidecar_args=["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=1", "--secure-serving=false"],
        is_default=False, archived=False,
    )
    base.update(kw)
    return CustomLlmdRelease(**base)


@pytest.fixture
async def release_v10(db):  # noqa: F811
    release = _v10_release()
    db.add(release)
    await db.flush()
    return release


@pytest.fixture
async def archived_v10(db):  # noqa: F811
    release = _v10_release(name="old", chart_version="v0.8.0", archived=True)
    db.add(release)
    await db.flush()
    return release


async def _default_id(db) -> UUID:  # noqa: F811
    return (await llmd_releases.default_release(db)).id


async def _create(db, user, protocol, release_id=None, **kw):  # noqa: F811
    return await create_job(db, user, protocol, count=1, llmd_release_id=release_id, **kw)


# ─── deploy bodies ────────────────────────────────────────────────────────────


def test_deploy_body_has_no_legacy_router():
    body = recipe_deployment.deploy_body(
        {"id": RID, "name": "r", "model_path": "/models/m", "serving_mode": "aggregated"},
        DeployTarget(model_name="m", namespace="ns", ingress_host="m.test", replicas=1),
    )
    dumped = body.model_dump(exclude_none=True)
    assert "aggregated_router" not in dumped and "llmd_release_id" not in dumped
    assert body.llmd_release_id is None


async def test_team_operator_deploy_uses_default_release(user_client, mock_db, mock_litellm, db_rows, default_release_v11):
    recipe = _register(db_rows, _recipe(id=UUID(RID), router=None, runtime=None))
    assert recipe.id == UUID(RID)
    app.dependency_overrides[serving_scopes] = lambda: [scope(None, "team-dev", "operator")]
    mock_litellm.get_model_info.return_value = []
    r = await user_client.post("/api/serving/deployments", json={**OPERATOR_BODY, "replicas": 1})
    assert r.status_code == 201, r.text
    created = [o for o in (c.args[0] for c in mock_db.add.call_args_list) if isinstance(o, CustomModelDeployment)]
    assert [str(d.llmd_release_id) for d in created] == [str(default_release_v11.id)]
    assert created[0].llmd_image_tags == {"epp": "v1.1.0", "envoy": "distroless-v1.40.2"}


# ─── validation create ────────────────────────────────────────────────────────


async def test_validation_records_release_and_creates_private_router(db, user, protocol, release_v10):  # noqa: F811
    job, _, _ = await _create(db, user, protocol, str(release_v10.id))
    assert job.llmd_release_id == release_v10.id
    await tick(db, job)
    await db.flush()
    await tick(db, job)
    await db.flush()
    dep = await db.scalar(select(CustomModelDeployment).where(CustomModelDeployment.validation_id == job.id))
    assert dep.llmd_release_id == release_v10.id
    stack = await db.get(CustomLlmdStack, dep.router_stack_id)
    assert stack.validation_private is True
    assert stack.llmd_release_id == release_v10.id


async def test_a_validation_without_a_release_records_the_default(db, user, protocol):  # noqa: F811
    job, _, _ = await _create(db, user, protocol)
    assert job.llmd_release_id == await _default_id(db)


async def test_an_unknown_release_is_refused(db, user, protocol):  # noqa: F811
    with pytest.raises(HTTPException) as error:
        await _create(db, user, protocol, str(uuid4()))
    assert error.value.status_code == 400


async def test_an_archived_release_is_refused(db, user, protocol, archived_v10):  # noqa: F811
    with pytest.raises(HTTPException) as error:
        await _create(db, user, protocol, str(archived_v10.id))
    assert error.value.status_code == 400


async def test_a_candidate_deploys_with_the_validations_release_not_the_default(db, user, protocol, release_v10):  # noqa: F811
    job, _, _ = await _create(db, user, protocol, str(release_v10.id))
    default_id = await _default_id(db)
    assert default_id != release_v10.id
    candidate = (await db.scalars(select(CustomValidationCandidate))).all()[0]
    deployment = service.unpack(candidate)["deployment"]
    assert deployment["llmd_release_id"] == str(release_v10.id)
    assert deployment["llmd_image_tags"] == llmd_releases.image_tags(release_v10, None, pd=False)
    assert deployment["router"]  # the snapshot's router, rendered for the release's feature set


async def _search_job(db, user, protocol, release_id):  # noqa: F811
    protocol["search"] = {"target_model": "example/model", "max_candidates": 2}
    job, _, _ = await create_job(db, user, protocol, count=0, llmd_release_id=release_id)
    await tick(db, job)
    return job


def _draft_add():
    draft = RecipeBody(
        name="baseline", model_path="example/model", image="engine:v1", gpu_count=2,
        engine_args={"max-model-len": 4096},
    ).model_dump(mode="json")
    return CandidateAdd(request_key="first", recipe=draft, expected_candidate_count=0, hypothesis="Baseline")


async def test_a_candidate_added_later_uses_the_validations_release(db, user, protocol, release_v10):  # noqa: F811
    job = await _search_job(db, user, protocol, str(release_v10.id))
    detail = await api.add_candidate(str(job.id), _draft_add(), user, db)
    candidate = await db.get(CustomValidationCandidate, UUID(detail["candidates"][0]["id"]))
    assert service.unpack(candidate)["deployment"]["llmd_release_id"] == str(release_v10.id)


async def test_a_candidate_can_still_join_a_validation_whose_release_was_archived(db, user, protocol, release_v10):  # noqa: F811
    job = await _search_job(db, user, protocol, str(release_v10.id))
    release_v10.archived = True
    await db.flush()
    preview = await api.preview_candidate(str(job.id), _draft_add(), user, db)
    assert preview["snapshot"]["deployment"]["llmd_release_id"] == str(release_v10.id)
    detail = await api.add_candidate(str(job.id), _draft_add(), user, db)
    candidate = await db.get(CustomValidationCandidate, UUID(detail["candidates"][0]["id"]))
    assert service.unpack(candidate)["deployment"]["llmd_release_id"] == str(release_v10.id)
    with pytest.raises(HTTPException) as error:  # but a NEW validation on it is refused
        await api.create_validation(
            ValidationCreate(
                request_key="another", name="Again", model_name="m", conditions=protocol,
                llmd_release_id=str(release_v10.id),
            ),
            user,
            db,
        )
    assert error.value.status_code == 400


async def test_a_validation_from_before_releases_falls_back_to_the_default(db, user, protocol):  # noqa: F811
    job, _, recipes = await _create(db, user, protocol)
    job.llmd_release_id = None  # created before validations recorded a release
    conditions = ValidationConditions.model_validate(job.conditions)
    snap = await service.snapshot(
        db, str(recipes[0].id), conditions, job.cluster_id, job.namespace, user, llmd_release_id=job.llmd_release_id
    )
    assert snap["deployment"]["llmd_release_id"] == str(await _default_id(db))


async def test_aggregated_candidate_gets_private_router(db, user, protocol):  # noqa: F811
    job, _, _ = await _create(db, user, protocol)
    await tick(db, job)
    await db.flush()
    await tick(db, job)
    await db.flush()
    attempt = await db.scalar(select(CustomValidationAttempt))
    dep = await db.get(CustomModelDeployment, attempt.deployment_id)
    assert dep.router_stack_id is not None
    assert (await db.get(CustomLlmdStack, dep.router_stack_id)).validation_private is True


# ─── marks ────────────────────────────────────────────────────────────────────


async def test_validation_mark_carries_release(db, user, protocol, release_v10):  # noqa: F811
    job, _, recipes = await _create(db, user, protocol, str(release_v10.id))
    candidate = (await db.scalars(select(CustomValidationCandidate))).all()[0]
    candidate.status = "passed"
    marks = await validation_marks(db, recipes)
    assert marks[recipes[0].id]["llmd_release_id"] == str(release_v10.id)


async def test_validation_mark_of_a_legacy_validation_has_no_release(db, user, protocol):  # noqa: F811
    job, _, recipes = await _create(db, user, protocol)
    job.llmd_release_id = None
    candidate = (await db.scalars(select(CustomValidationCandidate))).all()[0]
    candidate.status = "passed"
    marks = await validation_marks(db, recipes)
    assert marks[recipes[0].id]["llmd_release_id"] is None


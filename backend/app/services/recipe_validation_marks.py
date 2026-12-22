"""Which saved recipes are still the exact configuration a validation measured and passed."""

import uuid
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select

from app.db.models.custom_model_deployment import CustomModelDeployment
from app.db.models.custom_recipe_validation import CustomRecipeValidation as Job
from app.db.models.custom_recipe_validation import CustomValidationAttempt as Attempt
from app.db.models.custom_recipe_validation import CustomValidationCandidate as Candidate
from app.services.recipe_validations import SAVED_FROM_DEPLOYMENT, unpack

# A candidate being restored for publication has already passed its measurements.
PASSED = ("selected", "passed", "revalidating")


def _settings(recipe: dict) -> dict | None:
    """The recipe as today's schema reads it, without its name and description."""
    from app.api.serving_recipes import RecipeBody

    try:
        body = RecipeBody.model_validate(recipe).model_dump(mode="json")
    except ValidationError:
        return None  # a measurement today's schema cannot read says nothing about today's recipe
    return {k: v for k, v in body.items() if k not in ("name", "description")}


async def _as_saved(db, candidate, recipe: dict) -> dict | None:
    """The recipe as a search saved it: with the pins of the deployment the measurement ran on."""
    attempts = await db.scalars(
        select(Attempt).where(Attempt.candidate_id == candidate.id, Attempt.purpose == "compare")
    )
    measured = next((a for a in attempts.all() if a.state.get("outcome") == "passed" and a.deployment_id), None)
    dep = await db.get(CustomModelDeployment, measured.deployment_id) if measured else None
    return {**recipe, **{field: getattr(dep, field) for field in SAVED_FROM_DEPLOYMENT}} if dep else None


@dataclass(frozen=True)
class Evidence:
    """A passed candidate that names a recipe. Its settings may differ from the recipe's of today."""

    candidate: Any
    job_id: uuid.UUID
    job_name: str
    release_id: uuid.UUID | None
    by_search: bool  # the recipe is the one a search saved from this candidate


async def passed_candidates(db, recipes) -> dict[uuid.UUID, list[Evidence]]:
    """Recipe id → its passed candidates. The ones a validation selected come first, then the newest."""
    ids = {r.id for r in recipes}
    if not ids:
        return {}
    evidence: dict[uuid.UUID, list[Evidence]] = {}
    rows = await db.execute(
        select(Candidate, Job.id, Job.name, Job.llmd_release_id)
        .join(Job, Job.id == Candidate.validation_id)
        .where(Candidate.recipe_id.in_(ids), Candidate.status.in_(PASSED))
        .order_by(Candidate.created_at.desc())
    )
    for candidate, job_id, job_name, release_id in rows.all():
        evidence.setdefault(candidate.recipe_id, []).append(Evidence(candidate, job_id, job_name, release_id, False))
    # A recipe a search saved is linked from its job, not from the winning candidate.
    saved = {}
    jobs = await db.execute(
        select(Job.id, Job.name, Job.selected_candidate_id, Job.search_state, Job.llmd_release_id).where(
            Job.status == "succeeded"
        )
    )
    for job_id, job_name, winner_id, state, release_id in jobs.all():
        recipe_id = (state or {}).get("saved_recipe_id")
        if winner_id and recipe_id and uuid.UUID(recipe_id) in ids:
            saved[winner_id] = (uuid.UUID(recipe_id), job_id, job_name, release_id)
    if saved:
        winners = await db.scalars(select(Candidate).where(Candidate.id.in_(saved), Candidate.status.in_(PASSED)))
        for candidate in winners.all():
            recipe_id, job_id, job_name, release_id = saved[candidate.id]
            evidence.setdefault(recipe_id, []).append(Evidence(candidate, job_id, job_name, release_id, True))
    # The validation that selected it says more than one it merely passed.
    return {key: sorted(found, key=lambda e: e.candidate.status != "selected") for key, found in evidence.items()}


def current_settings(recipe) -> dict | None:
    from app.api.serving_recipes import _serialize

    return _settings(_serialize(recipe))


async def measured_settings(db, evidence: Evidence) -> dict | None:
    """The settings the candidate was measured with, comparable to ``current_settings``."""
    measured = unpack(evidence.candidate)["recipe"]
    if evidence.by_search:
        measured = await _as_saved(db, evidence.candidate, measured)
    return _settings(measured) if measured is not None else None


async def validation_marks(db, recipes) -> dict[uuid.UUID, dict]:
    """Recipe id → the validation its current settings passed.

    A candidate keeps the id of the recipe it came from even after a correction changed its
    settings, and a recipe can be edited after it was measured. Neither is the measured
    configuration, so the settings are compared and such recipes are left out.
    """
    evidence = await passed_candidates(db, recipes)
    marks = {}
    for recipe in recipes:
        current = current_settings(recipe) if recipe.id in evidence else None
        if current is None:
            continue
        for found in evidence[recipe.id]:
            if await measured_settings(db, found) == current:
                marks[recipe.id] = {
                    "id": str(found.job_id),
                    "name": found.job_name,
                    "outcome": "selected" if found.candidate.status == "selected" else "passed",
                    "llmd_release_id": str(found.release_id) if found.release_id else None,
                }
                break
    return marks

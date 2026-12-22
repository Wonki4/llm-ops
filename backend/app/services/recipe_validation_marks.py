"""Which saved recipes are still the exact configuration a validation measured and passed."""

import uuid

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


async def validation_marks(db, recipes) -> dict[uuid.UUID, dict]:
    """Recipe id → the validation its current settings passed.

    A candidate keeps the id of the recipe it came from even after a correction changed its
    settings, and a recipe can be edited after it was measured. Neither is the measured
    configuration, so the settings are compared and such recipes are left out.
    """
    from app.api.serving_recipes import _serialize

    ids = {r.id for r in recipes}
    if not ids:
        return {}
    evidence: dict[uuid.UUID, list] = {}
    rows = await db.execute(
        select(Candidate, Job.id, Job.name, Job.llmd_release_id)
        .join(Job, Job.id == Candidate.validation_id)
        .where(Candidate.recipe_id.in_(ids), Candidate.status.in_(PASSED))
        .order_by(Candidate.created_at.desc())
    )
    releases: dict[uuid.UUID, uuid.UUID | None] = {}
    for candidate, job_id, job_name, release_id in rows.all():
        releases[job_id] = release_id
        evidence.setdefault(candidate.recipe_id, []).append((candidate, job_id, job_name, False))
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
            saved[winner_id] = (uuid.UUID(recipe_id), job_id, job_name)
            releases[job_id] = release_id
    if saved:
        winners = await db.scalars(select(Candidate).where(Candidate.id.in_(saved), Candidate.status.in_(PASSED)))
        for candidate in winners.all():
            recipe_id, job_id, job_name = saved[candidate.id]
            evidence.setdefault(recipe_id, []).append((candidate, job_id, job_name, True))
    marks = {}
    for recipe in recipes:
        current = _settings(_serialize(recipe)) if recipe.id in evidence else None
        if current is None:
            continue
        # The validation that selected it says more than one it merely passed.
        for candidate, job_id, job_name, by_search in sorted(
            evidence[recipe.id], key=lambda found: found[0].status != "selected"
        ):
            measured = unpack(candidate)["recipe"]
            if by_search:
                measured = await _as_saved(db, candidate, measured)
            if measured is not None and _settings(measured) == current:
                outcome = "selected" if candidate.status == "selected" else "passed"
                release_id = releases.get(job_id)
                marks[recipe.id] = {
                    "id": str(job_id),
                    "name": job_name,
                    "outcome": outcome,
                    "llmd_release_id": str(release_id) if release_id else None,
                }
                break
    return marks

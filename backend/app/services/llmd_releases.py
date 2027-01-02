"""llm-d release lookups, image tag resolution and serialization.

A release is a registered bundle of chart source, feature set and images. This module
holds the pure helpers and the DB reads shared by the admin API, the deployment API and
the manifest renderers. It has no router.
"""

import uuid

from fastapi import HTTPException
from sqlalchemy import func, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.custom_llmd_release import CustomLlmdRelease
from app.db.models.custom_llmd_stack import CustomLlmdStack
from app.db.models.custom_recipe_validation import CustomRecipeValidation
from app.db.models.custom_model_deployment import CustomModelDeployment

MOVING_TAGS = frozenset({"main", "latest"})


async def default_release(db: AsyncSession) -> CustomLlmdRelease:
    result = await db.execute(select(CustomLlmdRelease).where(CustomLlmdRelease.is_default.is_(True)))
    release = result.scalar_one_or_none()
    if release is None:
        raise HTTPException(503, "No default llm-d release")
    return release


async def resolve(
    db: AsyncSession, release_id: str | uuid.UUID | None, *, for_new: bool
) -> CustomLlmdRelease:
    """The release for an id, or the default for None. Archived ones are refused for new work."""
    if release_id is None:
        return await default_release(db)
    if isinstance(release_id, str):
        try:
            release_id = uuid.UUID(release_id)
        except ValueError:
            raise HTTPException(400, "Unknown llm-d release") from None
    release = await db.get(CustomLlmdRelease, release_id)
    if release is None:
        raise HTTPException(400, "Unknown llm-d release")
    if for_new and release.archived:
        raise HTTPException(400, f"llm-d release '{release.name}' is archived")
    return release


# The images every release has fields for. Any other image is one of its ``extra_images``.
OWN_IMAGES = ("epp", "envoy", "sidecar")


def extra_images(release: CustomLlmdRelease) -> dict[str, dict]:
    """The release's images beyond the EPP, Envoy and sidecar ones, by slot. A row built or read
    without the column has none."""
    stored = getattr(release, "extra_images", None)
    return dict(stored) if isinstance(stored, dict) else {}


def image_tags(release: CustomLlmdRelease, overrides: dict | None, *, pd: bool) -> dict[str, str]:
    """Effective tag per image. Blank overrides fall back to the release tag."""
    overrides = overrides or {}
    extra = extra_images(release)
    for key in overrides:
        if key not in OWN_IMAGES and key not in extra:
            raise ValueError(f"release '{release.name}' has no image '{key}'")
    sidecar_override = overrides.get("sidecar")
    if isinstance(sidecar_override, str) and sidecar_override.strip() and not pd:
        raise ValueError("sidecar tag only applies to prefill/decode serving")

    def pick(key: str, fallback: str) -> str:
        value = overrides.get(key)
        return value.strip() if isinstance(value, str) and value.strip() else fallback

    tags = {"epp": pick("epp", release.epp_tag)}
    if release.envoy_repository:
        tags["envoy"] = pick("envoy", release.envoy_tag or "")
    if pd:
        tags["sidecar"] = pick("sidecar", release.sidecar_tag)
    for key, image in extra.items():
        tags[key] = pick(key, image["tag"])
    return tags


def _ref(repository: str, tag: str | None) -> str:
    """``repository:tag``; a blank tag (an untagged pin kept by migration 074) leaves it untagged."""
    return f"{repository}:{tag}" if tag else repository


def images(release: CustomLlmdRelease, tags: dict) -> dict:
    return {
        "epp": {
            "registry": release.epp_registry,
            "repository": release.epp_repository,
            "tag": tags.get("epp") or release.epp_tag,
        },
        "envoy": _ref(release.envoy_repository, tags.get("envoy") or release.envoy_tag)
        if release.envoy_repository else None,
        "sidecar": _ref(release.sidecar_repository, tags.get("sidecar") or release.sidecar_tag),
        # In the chart's order, whatever order the stored JSON comes back in.
        "extra": {
            key: {
                "registry": image["registry"],
                "repository": image["repository"],
                "tag": tags.get(key) or image["tag"],
            }
            for key, image in extra_images(release).items()
        },
    }


def moving_tags(tags: dict) -> list[str]:
    """Keys of the tags that point at a moving target."""
    return [key for key, tag in tags.items() if tag in MOVING_TAGS]


def usage_query():
    """Rows (release id, count) from every table that references a release: deployments,
    stacks and recipe validations. All three hold RESTRICT foreign keys."""
    selects = [
        select(model.llmd_release_id.label("release_id"), func.count().label("n"))
        .where(model.llmd_release_id.is_not(None))
        .group_by(model.llmd_release_id)
        for model in (CustomModelDeployment, CustomLlmdStack, CustomRecipeValidation)
    ]
    return union_all(*selects)


async def usage_counts(db: AsyncSession) -> dict[uuid.UUID, int]:
    """Rows per release across deployments, stacks and validations."""
    counts: dict[uuid.UUID, int] = {}
    for rid, count in (await db.execute(usage_query())).all():
        counts[rid] = counts.get(rid, 0) + count
    return counts


def sidecar(release: CustomLlmdRelease, tags: dict | None) -> tuple[str, list[str]]:
    """The decode sidecar image and args a release gives with these tags."""
    return images(release, tags or {})["sidecar"], list(release.sidecar_args or [])


async def sidecar_for(db: AsyncSession, dep) -> tuple[str | None, list[str] | None]:
    """Sidecar image and args for a prefill/decode deployment, else (None, None)."""
    if dep.serving_mode != "pd" or dep.llmd_release_id is None:
        return None, None
    release = await db.get(CustomLlmdRelease, dep.llmd_release_id)
    if release is None:
        return None, None
    return sidecar(release, dep.llmd_image_tags)


def serialize(release: CustomLlmdRelease, used: int) -> dict:
    own_tags = {"epp": release.epp_tag}
    if release.envoy_tag:
        own_tags["envoy"] = release.envoy_tag
    own_tags["sidecar"] = release.sidecar_tag
    extra = extra_images(release)
    own_tags.update({key: image["tag"] for key, image in extra.items()})
    return {
        "id": str(release.id),
        "name": release.name,
        "chart_repo": release.chart_repo,
        "chart_name": release.chart_name,
        "chart_version": release.chart_version,
        "feature_set": release.feature_set,
        "epp_registry": release.epp_registry,
        "epp_repository": release.epp_repository,
        "epp_tag": release.epp_tag,
        "envoy_repository": release.envoy_repository,
        "envoy_tag": release.envoy_tag,
        "sidecar_repository": release.sidecar_repository,
        "sidecar_tag": release.sidecar_tag,
        "sidecar_args": list(release.sidecar_args or []),
        "extra_images": {key: dict(image) for key, image in extra.items()},
        "is_default": release.is_default,
        "archived": release.archived,
        "description": release.description,
        "created_by": release.created_by,
        "updated_by": release.updated_by,
        "created_at": release.created_at.isoformat() if release.created_at else None,
        "updated_at": release.updated_at.isoformat() if release.updated_at else None,
        "used_by": used,
        "warnings": moving_tags(own_tags),
    }

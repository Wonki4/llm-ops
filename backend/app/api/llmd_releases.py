"""Admin endpoints for llm-d releases and the feature-set catalog.

Releases are never deleted, only archived. A release used by any deployment keeps its
chart and images fixed; only name and description may change.
"""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import require_super_user
from app.db.models.custom_llmd_release import CustomLlmdRelease
from app.db.models.custom_user import CustomUser
from app.db.session import get_db
from app.services import llmd_features, llmd_releases

router = APIRouter(prefix="/api/admin/llmd", tags=["llmd-releases"])

IN_USE_MESSAGE = "Release is in use; register a new release to change chart or images"
_TAG_FIELDS = ("epp_tag", "envoy_tag", "sidecar_tag")
_LOCKED_FIELDS = (
    "chart_repo", "chart_name", "chart_version", "feature_set",
    "epp_registry", "epp_repository", "epp_tag",
    "envoy_repository", "envoy_tag",
    "sidecar_repository", "sidecar_tag", "sidecar_args",
)


class ReleaseInput(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    chart_repo: str
    chart_name: str
    chart_version: str
    feature_set: str
    epp_registry: str
    epp_repository: str
    epp_tag: str
    envoy_repository: str | None = None
    envoy_tag: str | None = None
    sidecar_repository: str
    sidecar_tag: str
    sidecar_args: list[str] | None = None
    description: str | None = None

    @field_validator("feature_set")
    @classmethod
    def _known_feature_set(cls, v: str) -> str:
        llmd_features.get(v)  # ValueError -> 422
        return v

    @field_validator("epp_tag", "sidecar_tag", "envoy_tag", mode="before")
    @classmethod
    def _strip_tag(cls, v):
        return v.strip() if isinstance(v, str) else v

    @model_validator(mode="after")
    def _check(self) -> "ReleaseInput":
        for field in _TAG_FIELDS:
            value = getattr(self, field)
            if value is not None and not value:
                raise ValueError(f"{field} must not be blank")
        if (self.envoy_repository is None) != (self.envoy_tag is None):
            raise ValueError("envoy_repository and envoy_tag must be given together")
        if self.envoy_repository is not None and not self.envoy_repository.strip():
            raise ValueError("envoy_repository must not be blank")
        if self.sidecar_args is None:
            self.sidecar_args = list(llmd_features.get(self.feature_set).default_sidecar_args)
        return self


class ArchiveRequest(BaseModel):
    archived: bool


def _now() -> datetime:
    return datetime.now(UTC)


async def _name_taken(db: AsyncSession, name: str, *, exclude: uuid.UUID | None = None) -> bool:
    result = await db.execute(select(CustomLlmdRelease).where(CustomLlmdRelease.name == name))
    other = result.scalar_one_or_none()
    return other is not None and other.id != exclude


async def _flush_unique(db: AsyncSession, name: str) -> None:
    """Flush, turning a lost name race into the same 409 as the pre-check."""
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, f"Release '{name}' already exists") from None


async def _get_or_404(db: AsyncSession, release_id: uuid.UUID) -> CustomLlmdRelease:
    release = await db.get(CustomLlmdRelease, release_id)
    if release is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "llm-d release not found")
    return release


@router.get("/feature-sets")
async def list_feature_sets(_: CustomUser = Depends(require_super_user)) -> list[dict]:
    return llmd_features.feature_sets_payload()


@router.get("/releases")
async def list_releases(
    db: AsyncSession = Depends(get_db), _: CustomUser = Depends(require_super_user)
) -> list[dict]:
    result = await db.execute(
        select(CustomLlmdRelease).order_by(CustomLlmdRelease.created_at.desc(), CustomLlmdRelease.name)
    )
    counts = await llmd_releases.usage_counts(db)
    return [llmd_releases.serialize(r, counts.get(r.id, 0)) for r in result.scalars().all()]


@router.post("/releases", status_code=status.HTTP_201_CREATED)
async def create_release(
    body: ReleaseInput,
    db: AsyncSession = Depends(get_db),
    user: CustomUser = Depends(require_super_user),
) -> dict:
    if await _name_taken(db, body.name):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Release '{body.name}' already exists")
    now = _now()
    release = CustomLlmdRelease(
        id=uuid.uuid4(),
        **body.model_dump(),
        is_default=False,
        archived=False,
        created_by=user.user_id,
        updated_by=user.user_id,
        created_at=now,
        updated_at=now,
    )
    db.add(release)
    await _flush_unique(db, body.name)
    return llmd_releases.serialize(release, 0)


@router.put("/releases/{release_id}")
async def update_release(
    release_id: uuid.UUID,
    body: ReleaseInput,
    db: AsyncSession = Depends(get_db),
    user: CustomUser = Depends(require_super_user),
) -> dict:
    release = await _get_or_404(db, release_id)
    used = (await llmd_releases.usage_counts(db)).get(release.id, 0)
    if used and any(getattr(body, f) != getattr(release, f) for f in _LOCKED_FIELDS):
        raise HTTPException(status.HTTP_409_CONFLICT, IN_USE_MESSAGE)
    if body.name != release.name and await _name_taken(db, body.name, exclude=release.id):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Release '{body.name}' already exists")
    for field in ("name", "description", *_LOCKED_FIELDS):
        setattr(release, field, getattr(body, field))
    release.updated_by = user.user_id
    release.updated_at = _now()
    await _flush_unique(db, body.name)
    return llmd_releases.serialize(release, used)


@router.post("/releases/{release_id}/default")
async def set_default_release(
    release_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CustomUser = Depends(require_super_user),
) -> dict:
    release = await _get_or_404(db, release_id)
    if release.archived:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "An archived release cannot be the default")
    used = (await llmd_releases.usage_counts(db)).get(release.id, 0)
    if release.is_default:
        return llmd_releases.serialize(release, used)
    current = await db.execute(select(CustomLlmdRelease).where(CustomLlmdRelease.is_default.is_(True)))
    now = _now()
    for old in current.scalars().all():
        old.is_default = False
        old.updated_by = user.user_id
        old.updated_at = now
    await db.flush()  # the partial unique index must never see two defaults
    release.is_default = True
    release.updated_by = user.user_id
    release.updated_at = now
    await db.flush()
    return llmd_releases.serialize(release, used)


@router.post("/releases/{release_id}/archive")
async def archive_release(
    release_id: uuid.UUID,
    body: ArchiveRequest,
    db: AsyncSession = Depends(get_db),
    user: CustomUser = Depends(require_super_user),
) -> dict:
    release = await _get_or_404(db, release_id)
    if body.archived and release.is_default:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The default release cannot be archived")
    release.archived = body.archived
    release.updated_by = user.user_id
    release.updated_at = _now()
    await db.flush()
    used = (await llmd_releases.usage_counts(db)).get(release.id, 0)
    return llmd_releases.serialize(release, used)

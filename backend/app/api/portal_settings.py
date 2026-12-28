"""Portal settings endpoints (Super User only)."""

import json
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import get_current_user, require_super_user
from app.db.models.custom_user import CustomUser
from app.db.session import get_db
from app.services import common_labels
from app.services.deployment_capacity import DEFAULT_NO_AFFINITY_DISCOUNT
from app.services.litellm_totals import NO_BUDGET
from app.services.personal_budget_requests import ENABLED_KEY, MAX_KEY, is_enabled, the_most
from app.services.portal_keys import ONLY_GATEWAY_KEY

router = APIRouter(prefix="/api/settings", tags=["settings"])


class UpdateSettingsRequest(BaseModel):
    default_tpm_limit: int | None = None
    default_rpm_limit: int | None = None
    default_team_id: str | None = None
    personal_keys_beta_enabled: bool | None = None
    capacity_no_affinity_discount_percent: float | None = Field(None, ge=0, le=90)
    personal_budget_requests_enabled: bool | None = None
    personal_budget_request_max: Decimal | None = Field(None, gt=0, lt=NO_BUDGET, decimal_places=2)


PERSONAL_KEYS_BETA_KEY = "personal_keys_beta_enabled"


NO_AFFINITY_DISCOUNT_KEY = "capacity_no_affinity_discount_percent"


def _as_discount(value: str | None) -> float:
    try:
        percent = float(value)
    except (TypeError, ValueError):
        return DEFAULT_NO_AFFINITY_DISCOUNT
    return percent if 0 <= percent <= 90 else DEFAULT_NO_AFFINITY_DISCOUNT


async def no_affinity_discount(db: AsyncSession) -> float:
    """Percent taken off a measurement scaled up to more replicas without affinity routing."""
    result = await db.execute(
        text("SELECT value FROM custom_portal_settings WHERE key = :key"), {"key": NO_AFFINITY_DISCOUNT_KEY}
    )
    return _as_discount(result.scalar_one_or_none())


def _as_bool(value: str | None) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


async def personal_keys_beta_enabled(db: AsyncSession) -> bool:
    """Whether personal (team-less) keys may be minted right now."""
    result = await db.execute(
        text("SELECT value FROM custom_portal_settings WHERE key = :key"), {"key": PERSONAL_KEYS_BETA_KEY}
    )
    return _as_bool(result.scalar_one_or_none())


@router.get("")
async def get_settings(
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Get portal settings. All authenticated users can read."""
    visible_keys = [
        "default_tpm_limit", "default_rpm_limit", "default_team_id", "hidden_teams",
        "hidden_teams_strict", PERSONAL_KEYS_BETA_KEY, NO_AFFINITY_DISCOUNT_KEY, ENABLED_KEY, MAX_KEY,
        ONLY_GATEWAY_KEY,
    ]
    result = await db.execute(
        text("SELECT key, value FROM custom_portal_settings WHERE key = ANY(:keys)"), {"keys": visible_keys}
    )
    settings = {r["key"]: r["value"] for r in result.mappings()}
    return {
        "default_tpm_limit": int(settings.get("default_tpm_limit", "100000")),
        "default_rpm_limit": int(settings.get("default_rpm_limit", "1000")),
        "default_team_id": settings.get("default_team_id", ""),
        "hidden_teams": json.loads(settings.get("hidden_teams", "[]")),
        "hidden_teams_strict": json.loads(settings.get("hidden_teams_strict", "[]")),
        PERSONAL_KEYS_BETA_KEY: _as_bool(settings.get(PERSONAL_KEYS_BETA_KEY)),
        NO_AFFINITY_DISCOUNT_KEY: _as_discount(settings.get(NO_AFFINITY_DISCOUNT_KEY)),
        ENABLED_KEY: is_enabled(settings.get(ENABLED_KEY)),
        MAX_KEY: the_most(settings.get(MAX_KEY)),
        ONLY_GATEWAY_KEY: settings.get(ONLY_GATEWAY_KEY) == "true",
    }


@router.put("")
async def update_settings(
    body: UpdateSettingsRequest,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Update portal settings (Super User only)."""
    updates = body.model_dump(exclude_unset=True)
    for key, value in updates.items():
        if isinstance(value, bool):
            value = "true" if value else "false"
        if key == MAX_KEY and value is None:
            value = ""  # as much as they want
        if value is not None:
            await db.execute(
                text(
                    "INSERT INTO custom_portal_settings (key, value, updated_by) "
                    "VALUES (:key, :value, :updated_by) "
                    "ON CONFLICT (key) DO UPDATE SET value = :value, updated_by = :updated_by"
                ),
                {"key": key, "value": str(value), "updated_by": user.user_id},
            )
    await db.commit()
    return await get_settings(user=user, db=db)


@router.get("/default-team-rules")
async def get_default_team_rules(
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Get prefix-based default team rules (Super User only)."""
    result = await db.execute(text("SELECT value FROM custom_portal_settings WHERE key = 'default_team_rules'"))
    raw = result.scalar()
    return {"rules": json.loads(raw) if raw else []}


@router.put("/default-team-rules")
async def update_default_team_rules(
    body: list[dict],
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Update prefix-based default team rules (Super User only).

    Body format: [{"prefix": "X", "teams": ["team-a", "team-b"]}, ...]
    """
    await db.execute(
        text(
            "INSERT INTO custom_portal_settings (key, value, updated_by) "
            "VALUES ('default_team_rules', :value, :updated_by) "
            "ON CONFLICT (key) DO UPDATE SET value = :value, updated_by = :updated_by"
        ),
        {"value": json.dumps(body), "updated_by": user.user_id},
    )
    await db.commit()
    return {"rules": body}


class HiddenTeamsBody(BaseModel):
    # Default hiding: gone from discovery only; members keep the team.
    hidden_teams: list[str] = []
    # Strict hiding: gone from members too — only super users see it.
    hidden_teams_strict: list[str] = []


@router.get("/hidden-teams")
async def get_hidden_teams(
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Get hidden team IDs per mode (Super User only)."""
    result = await db.execute(
        text("SELECT key, value FROM custom_portal_settings WHERE key IN ('hidden_teams', 'hidden_teams_strict')")
    )
    rows = {r["key"]: r["value"] for r in result.mappings()}
    return {
        "hidden_teams": json.loads(rows["hidden_teams"]) if rows.get("hidden_teams") else [],
        "hidden_teams_strict": (json.loads(rows["hidden_teams_strict"]) if rows.get("hidden_teams_strict") else []),
    }


@router.put("/hidden-teams")
async def update_hidden_teams(
    body: HiddenTeamsBody,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Update hidden team IDs per mode (Super User only). A team can be in
    only one mode — strict wins if sent in both lists."""
    strict = list(dict.fromkeys(body.hidden_teams_strict))
    base = [t for t in dict.fromkeys(body.hidden_teams) if t not in strict]
    for key, value in (("hidden_teams", base), ("hidden_teams_strict", strict)):
        await db.execute(
            text(
                "INSERT INTO custom_portal_settings (key, value, updated_by) "
                f"VALUES ('{key}', :value, :updated_by) "
                "ON CONFLICT (key) DO UPDATE SET value = :value, updated_by = :updated_by"
            ),
            {"value": json.dumps(value), "updated_by": user.user_id},
        )
    await db.commit()
    return {"hidden_teams": base, "hidden_teams_strict": strict}


class TeamVisibilityBody(BaseModel):
    mode: Literal["visible", "discovery", "strict"]


@router.patch("/hidden-teams/{team_id}")
async def update_team_visibility(
    team_id: str,
    body: TeamVisibilityBody,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Change one team's visibility without replacing other teams' settings."""
    # Update both rows in the same order as the legacy bulk PUT. PostgreSQL's
    # row locks serialize concurrent changes while preserving unrelated IDs.
    for key, selected in (
        ("hidden_teams", body.mode == "discovery"),
        ("hidden_teams_strict", body.mode == "strict"),
    ):
        await db.execute(
            text(
                "INSERT INTO custom_portal_settings (key, value, updated_by) "
                "VALUES (:key, :addition, :updated_by) "
                "ON CONFLICT (key) DO UPDATE SET value = CAST("
                "(CAST(custom_portal_settings.value AS jsonb) - CAST(:team_id AS text)) || CAST(:addition AS jsonb) "
                "AS text), updated_by = :updated_by, updated_at = now()"
            ),
            {"key": key, "addition": json.dumps([team_id] if selected else []),
             "team_id": team_id, "updated_by": user.user_id},
        )
    await db.commit()
    return await get_hidden_teams(user=user, db=db)


class PodLabelsBody(BaseModel):
    # {key: value}; the value is fixed text and/or {{model_name}} / {{namespace}} / {{gpu_type}}.
    labels: dict[str, str] = {}
    annotations: dict[str, str] = {}


@router.get("/pod-labels")
async def get_pod_labels(
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """The common pod labels and annotations every serving pod gets (Super User only)."""
    return await common_labels.load_rules(db)


@router.put("/pod-labels")
async def update_pod_labels(
    body: PodLabelsBody,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Replace the common pod labels and annotations (Super User only). Deployments take
    them on their next create or re-apply; running pods keep theirs until then."""
    try:
        rules = {
            "labels": common_labels.validate_rules(body.labels),
            "annotations": common_labels.validate_annotation_rules(body.annotations),
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    keys = {"labels": common_labels.LABELS_KEY, "annotations": common_labels.ANNOTATIONS_KEY}
    for kind, value in rules.items():
        await db.execute(
            text(
                "INSERT INTO custom_portal_settings (key, value, updated_by) "
                "VALUES (:key, :value, :updated_by) "
                "ON CONFLICT (key) DO UPDATE SET value = :value, updated_by = :updated_by"
            ),
            {"key": keys[kind], "value": json.dumps(value), "updated_by": user.user_id},
        )
    await db.commit()
    return rules

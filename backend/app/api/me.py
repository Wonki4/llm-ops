"""User session/profile endpoints."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.portal_settings import personal_keys_beta_enabled
from app.auth.deps import get_current_user
from app.db.models.custom_user import CustomUser
from app.db.session import get_db, get_litellm_db
from app.services.personal_access import grant_state, has_grant
from app.services.usage_breakdown import add_sums, empty_sums, key_directory, nest_by_key, usage_by_key_and_model

router = APIRouter(prefix="/api/me", tags=["me"])

SUPPORTED_LOCALES = {"ko", "en"}


class UpdateLocaleRequest(BaseModel):
    locale: str = Field(..., min_length=2, max_length=8)


@router.get("")
async def get_me(
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Get current user profile (+ the personal-key grant and limits on the LiteLLM user row)."""
    result = await litellm_db.execute(
        text(
            "SELECT spend, max_budget, models, tpm_limit, rpm_limit, budget_duration, budget_reset_at "
            'FROM "LiteLLM_UserTable" '
            "WHERE user_id = :user_id"
        ),
        {"user_id": user.user_id},
    )
    row = result.mappings().first()
    grant = list(row["models"] or []) if row else []
    beta = await personal_keys_beta_enabled(db)

    # Determine effective role: super_user > team_admin > user
    role = user.global_role.value
    if role != "super_user":
        admin_check = await litellm_db.execute(
            text('SELECT 1 FROM "LiteLLM_TeamTable" WHERE :user_id = ANY(COALESCE(admins, ARRAY[]::text[])) LIMIT 1'),
            {"user_id": user.user_id},
        )
        if admin_check.scalar_one_or_none() is not None:
            role = "team_admin"

    return {
        "user_id": user.user_id,
        "email": user.email,
        "display_name": user.display_name,
        "role": role,
        "locale": user.locale,
        # LiteLLM adds the cost of every key that carries this user's id, team keys included, and
        # compares that sum with max_budget on team-less keys. It returns to zero at
        # budget_reset_at, which exists only with a budget_duration.
        "spend": float(row["spend"]) if row else 0,
        "max_budget": row["max_budget"] if row else None,
        "budget_duration": row["budget_duration"] if row else None,
        "budget_reset_at": row["budget_reset_at"].isoformat() if row and row["budget_reset_at"] else None,
        "tpm_limit": row["tpm_limit"] if row else None,
        "rpm_limit": row["rpm_limit"] if row else None,
        # Personal keys (Beta): what the user row grants and whether a key can be minted now.
        "models": grant,
        "personal_access": grant_state(grant),
        "personal_keys_beta_enabled": beta,
        "personal_keys_enabled": beta and has_grant(grant),
    }


@router.get("/personal-usage")
async def my_personal_usage(
    start_date: str,
    end_date: str,
    user: CustomUser = Depends(get_current_user),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """The caller's personal-key usage over a date range, per key and then per model group.

    Personal keys are the caller's keys without a team, deleted ones included. Same source as the
    team usage tab (LiteLLM_DailyUserSpend), so the caller's team keys are left to their teams'
    tabs. `start_date`/`end_date` are inclusive `YYYY-MM-DD`. Keys and their model groups are
    ordered by spend.
    """
    mine = await key_directory(litellm_db, user_id=user.user_id)
    directory = {token: info for token, info in mine.items() if info.personal}
    rows = await usage_by_key_and_model(litellm_db, start=start_date, end=end_date, tokens=list(directory))
    keys = nest_by_key(rows, directory, {})
    totals = empty_sums()
    for key in keys:
        add_sums(totals, key)
    return {"totals": totals, "keys": keys}


@router.patch("/locale")
async def update_locale(
    body: UpdateLocaleRequest,
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Update the current user's UI locale preference."""
    if body.locale not in SUPPORTED_LOCALES:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported locale. Supported: {sorted(SUPPORTED_LOCALES)}",
        )
    await db.execute(
        text("UPDATE custom_users SET locale = :locale WHERE user_id = :user_id"),
        {"locale": body.locale, "user_id": user.user_id},
    )
    return {"locale": body.locale}

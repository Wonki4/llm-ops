"""Effective-budget resolution and serialization for member budget boosts."""

import uuid
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.litellm import LiteLLMClient
from app.db.models.custom_member_budget_boost import CustomMemberBudgetBoost
from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.services.litellm_totals import NO_BUDGET, limit_or_none
from app.services.model_budgets import ALL_MODELS, dollars
from app.services.model_rate_limits import Caller, pick


async def _team_default_member_budget(litellm_db: AsyncSession, team_id: str) -> float | None:
    """The team's default member max_budget (metadata.team_member_budget_id row)."""
    metadata = (
        await litellm_db.execute(
            text('SELECT metadata FROM "LiteLLM_TeamTable" WHERE team_id = :team_id'),
            {"team_id": team_id},
        )
    ).scalar()
    if not metadata or not isinstance(metadata, dict):
        return None
    budget_id = metadata.get("team_member_budget_id")
    if not budget_id:
        return None
    row = (
        await litellm_db.execute(
            text('SELECT max_budget FROM "LiteLLM_BudgetTable" WHERE budget_id = :budget_id'),
            {"budget_id": budget_id},
        )
    ).mappings().first()
    if row and row["max_budget"] is not None:
        return float(row["max_budget"])
    return None


async def resolve_effective_budget(
    litellm_db: AsyncSession, team_id: str, user_id: str
) -> float | None:
    """The member's current effective max_budget.

    Prefers the membership's dedicated budget row; falls back to the team's
    default member budget. None means unset/unlimited.
    """
    result = await litellm_db.execute(
        text(
            "SELECT b.max_budget "
            'FROM "LiteLLM_TeamMembership" m '
            'LEFT JOIN "LiteLLM_BudgetTable" b ON m.budget_id = b.budget_id '
            "WHERE m.team_id = :team_id AND m.user_id = :user_id"
        ),
        {"team_id": team_id, "user_id": user_id},
    )
    row = result.mappings().first()
    if row and row["max_budget"] is not None:
        return limit_or_none(float(row["max_budget"]), NO_BUDGET)
    return await _team_default_member_budget(litellm_db, team_id)


async def budget_to_raise(db: AsyncSession, litellm_db: AsyncSession, team_id: str, user_id: str) -> float | None:
    """The budget a raise lifts for a time: LiteLLM's, or the gateway's where LiteLLM applies none."""
    held = await resolve_effective_budget(litellm_db, team_id, user_id)
    return await _gateway_budget(db, team_id, user_id) if held is None else held


async def _gateway_budget(db: AsyncSession, team_id: str, user_id: str) -> float | None:
    of_members = select(Budget).where(
        Budget.scope == "team_user",
        Budget.model == ALL_MODELS,
        Budget.team_id.in_(["", team_id]),
        Budget.user_id.in_(["", user_id]),
    )
    rule = pick(list(await db.scalars(of_members)), Caller(user_id, team_id, "")).get("team_user")
    return rule and dollars(rule.nanos)


async def set_in_litellm(
    db: AsyncSession, litellm: LiteLLMClient, litellm_db: AsyncSession, team_id: str, user_id: str, budget: float
) -> None:
    """Raise or restore the budget LiteLLM applies to a member.

    Where only the gateway has one, LiteLLM's would hold them at all they ever spent, so it gets none.
    """
    held = await resolve_effective_budget(litellm_db, team_id, user_id)
    if held is not None or await _gateway_budget(db, team_id, user_id) is None:
        await litellm.update_team_member(team_id, user_id, max_budget_in_team=budget)


def serialize_boost(row: CustomMemberBudgetBoost) -> dict:
    return {
        "id": str(row.id),
        "team_id": row.team_id,
        "user_id": row.user_id,
        "original_max_budget": row.original_max_budget,
        "boost_max_budget": row.boost_max_budget,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "status": row.status,
        "reverted_at": row.reverted_at.isoformat() if row.reverted_at else None,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def active_boost(db: AsyncSession, team_id: str, user_id: str) -> CustomMemberBudgetBoost | None:
    """The raise of this member that LiteLLM still applies."""
    return (
        await db.execute(
            select(CustomMemberBudgetBoost).where(
                CustomMemberBudgetBoost.team_id == team_id,
                CustomMemberBudgetBoost.user_id == user_id,
                CustomMemberBudgetBoost.status == "active",
            )
        )
    ).scalar_one_or_none()


async def apply_member_budget_boost(
    db,
    litellm: LiteLLMClient,
    litellm_db,
    *,
    team_id: str,
    user_id: str,
    boost_max_budget: float,
    expires_at: datetime,
    created_by: str | None,
) -> CustomMemberBudgetBoost:
    """Apply (or re-apply) a member budget boost, then push the raised budget to
    LiteLLM.

    If the member already has an active boost, that row is UPDATED to the new
    amount/expiry in place — its ``original_max_budget`` is preserved (never
    re-snapshotted from the already-boosted current budget), so revert still
    restores the true pre-boost budget. Otherwise the current effective budget
    is snapshotted and a new row is reserved before the LiteLLM apply (so a
    race yields 409 and a LiteLLM failure rolls the reserved row back).
    Raises 400 (non-positive / non-future / no revertable budget for a first
    boost), 409 (create race), 502 (LiteLLM failure)."""
    if not 0 < boost_max_budget < NO_BUDGET:
        raise HTTPException(status_code=400, detail="Boosted budget must be positive and below $1,000,000,000")
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if expires_at <= datetime.now(UTC):
        raise HTTPException(status_code=400, detail="Boost end time must be in the future")

    existing = await active_boost(db, team_id, user_id)
    if existing is not None:
        # Re-boost: change the amount/expiry, keep the original snapshot.
        existing.boost_max_budget = boost_max_budget
        existing.expires_at = expires_at
        existing.created_by = created_by
        boost = existing
        await db.flush()
    else:
        original = await budget_to_raise(db, litellm_db, team_id, user_id)
        if original is None:
            raise HTTPException(
                status_code=400,
                detail="Member has no budget limit to boost — set a budget first",
            )
        boost = CustomMemberBudgetBoost(
            id=uuid.uuid4(),
            team_id=team_id,
            user_id=user_id,
            original_max_budget=original,
            boost_max_budget=boost_max_budget,
            expires_at=expires_at,
            status="active",
            created_by=created_by,
        )
        db.add(boost)
        try:
            await db.flush()
        except IntegrityError:
            raise HTTPException(status_code=409, detail="An active boost already exists for this member")

    try:
        await set_in_litellm(db, litellm, litellm_db, team_id, user_id, boost_max_budget)
    except Exception as e:  # noqa: BLE001 — surfaced as 502; get_db rolls back the reserved row
        raise HTTPException(status_code=502, detail=f"Failed to apply boosted budget: {e}")

    await db.refresh(boost)
    return boost

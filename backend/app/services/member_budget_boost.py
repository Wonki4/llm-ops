"""Effective-budget resolution and serialization for member budget boosts."""

import uuid
from datetime import UTC, datetime
from typing import NamedTuple, TypeVar

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.litellm import LiteLLMClient
from app.db.models.custom_member_budget_boost import CustomMemberBudgetBoost
from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_model_rate_limit import CustomModelRateLimit as RateLimit
from app.services.budget_periods import window
from app.services.litellm_totals import (
    NO_BUDGET,
    Totals,
    follow_the_team,
    give_member,
    limit_or_none,
    members_totals,
    totals_of,
    write_totals,
)
from app.services.model_budgets import ALL_MODELS, Subject, dollars, raises
from app.services.model_rate_limits import Caller, pick

R = TypeVar("R", Budget, RateLimit)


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


async def _rules(db: AsyncSession, table: type[R], team_id: str, user_ids: list[str]) -> list[R]:
    """The gateway's budgets, or its limits, over all models that can apply to these members."""
    return list(
        await db.scalars(
            select(table).where(
                table.scope == "team_user",
                table.model == ALL_MODELS,
                table.team_id.in_(["", team_id]),
                table.user_id.in_(["", *user_ids]),
            )
        )
    )


class Applied(NamedTuple):
    """What holds somebody over all models. None is no limit, and a period nobody can choose here."""

    budget: float | None = None
    period: str | None = None
    tpm: int | None = None
    rpm: int | None = None


def _rule_for(rules: list[R], team_id: str, user_id: str) -> R | None:
    return pick(rules, Caller(user_id, team_id, "")).get("team_user")


def _picked(rules: list[Budget], team_id: str, user_id: str) -> Applied:
    rule = _rule_for(rules, team_id, user_id)
    return Applied(dollars(rule.nanos), rule.period) if rule and rule.nanos is not None else Applied()


def _smaller(one: int | None, other: int | None) -> int | None:
    return min((value for value in (one, other) if value is not None), default=None)


async def _gateway_budget(db: AsyncSession, team_id: str, user_id: str) -> float | None:
    return _picked(await _rules(db, Budget, team_id, [user_id]), team_id, user_id).budget


async def applied_budgets(
    db: AsyncSession, litellm_db: AsyncSession, team_id: str, user_ids: list[str]
) -> dict[str, Applied]:
    """The budget over all models that holds each of these members now, raised or not, and the TPM and RPM.

    LiteLLM and the gateway both hold them to a rate, so it is the smaller one.
    """
    totals, at = await members_totals(litellm_db, team_id, user_ids), datetime.now(UTC)
    if not totals:
        return {}
    found = {}
    for user_id, now in totals.items():
        counts = now.applied.window(at)
        found[user_id] = Applied(now.applied_budget, counts and counts.period)
    if only_gateway := [user_id for user_id, applied in found.items() if applied.budget is None]:
        rules, raised = await _rules(db, Budget, team_id, only_gateway), await raises(db, team_id)
        for user_id in only_gateway:
            applied = _picked(rules, team_id, user_id)
            lifted = dollars(raised.get(Subject("team_user", team_id, user_id), 0))
            found[user_id] = applied if applied.budget is None else applied._replace(budget=max(applied.budget, lifted))
    limits = await _rules(db, RateLimit, team_id, list(found))
    for user_id, now in totals.items():
        limit, (tpm, rpm) = _rule_for(limits, team_id, user_id), now.rate
        if limit:
            tpm, rpm = _smaller(tpm, limit.tpm), _smaller(rpm, limit.rpm)
        found[user_id] = found[user_id]._replace(tpm=tpm, rpm=rpm)
    return found


async def end_raise(
    db: AsyncSession, litellm: LiteLLMClient, litellm_db: AsyncSession, boost: CustomMemberBudgetBoost
) -> None:
    """Give the member the budget in LiteLLM that applies without the raise.

    Someone without a budget of their own follows the team's again, which may have changed meanwhile.
    """
    team_id, user_id, before = boost.team_id, boost.user_id, boost.original_max_budget
    member = Subject("team_user", team_id, user_id)
    now = await totals_of(litellm_db, member)
    if now is None:
        return  # they left the team
    team = now.common or Totals("")
    rules = await _rules(db, Budget, team_id, [user_id])
    of_team = {rule.user_id: rule for rule in rules if rule.team_id}
    own, each = of_team.get(user_id), of_team.get("")
    # What LiteLLM applied was the team's, or the team's has been set again since.
    follows = own is None and (before == team.budget or (each is not None and each.updated_at > boost.created_at))
    if follows:
        if now.own and (now.tpm, now.rpm) == (team.tpm, team.rpm):
            await write_totals(litellm, litellm_db, member, now, reset=True)
        elif now.own:
            await follow_the_team(litellm, litellm_db, member, now)
    elif now.applied_budget is None and _picked(rules, team_id, user_id).budget is not None:
        pass  # only the gateway has a budget, so LiteLLM was left alone
    elif own:
        of_time = window(own.period, own.since, datetime.now(UTC))
        await write_totals(litellm, litellm_db, member, now, budget=dollars(own.nanos), window=of_time)
    else:
        await litellm.update_team_member(team_id, user_id, max_budget_in_team=before)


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
    re-snapshotted from the already-boosted current budget), so its end still
    knows the true pre-boost budget. Otherwise the current effective budget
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
        # Where only the gateway has a budget, LiteLLM's would hold them at all they ever spent, so it gets none.
        held = await resolve_effective_budget(litellm_db, team_id, user_id)
        if held is not None or await _gateway_budget(db, team_id, user_id) is None:
            member = Subject("team_user", team_id, user_id)
            now = await totals_of(litellm_db, member) or Totals("")
            await give_member(litellm, litellm_db, member, now, boost_max_budget)
    except Exception as e:  # noqa: BLE001 — surfaced as 502; get_db rolls back the reserved row
        raise HTTPException(status_code=502, detail=f"Failed to apply boosted budget: {e}")

    await db.refresh(boost)
    return boost

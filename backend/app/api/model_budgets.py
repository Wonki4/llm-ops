"""Monthly budgets the inference gateway enforces, with what was spent beside them.

Super users set them. A user can read those that apply to them, their keys and their teams.
Money is in dollars here, and in nano-dollars everywhere else.
"""

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field
from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.model_rate_limits import RuleSubject
from app.auth.deps import get_current_user, require_super_user
from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_user import CustomUser
from app.db.session import get_db, get_litellm_db
from app.jobs.apply_cost_schedule import schedule_tz
from app.services.model_budgets import ALL_MODELS, DOLLAR, Subject, months, spend_of
from app.services.model_rate_limits import Caller, keys_named, pick, source_of, team_names

router = APIRouter(tags=["model-budgets"])


class BudgetBody(RuleSubject):
    budget: Decimal | None = Field(None, ge=0, le=10**9, decimal_places=2)


def _dollars(nanos: int | None) -> float | None:
    return None if nanos is None else nanos / DOLLAR


# ─── Budgets of one model ─────────────────────────────────────


def _serialize(rule: Budget, teams: dict, keys: dict) -> dict:
    alias, owner = keys.get(rule.key_hash, (None, None))
    return {
        "id": str(rule.id),
        "model": rule.model,
        "scope": rule.scope,
        "team_id": rule.team_id,
        "team_alias": teams.get(rule.team_id),
        "user_id": rule.user_id,
        "key_hash": rule.key_hash,
        "key_alias": alias,
        "key_owner": owner,
        "budget": _dollars(rule.nanos),
        "updated_by": rule.updated_by,
        "updated_at": rule.updated_at.isoformat() if rule.updated_at else None,
    }


@router.get("/api/admin/model-budgets")
async def list_budgets(
    model: str = Query(min_length=1, max_length=256),
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """The budgets of one model, or those over all models for ``*``."""
    rules = (
        await db.scalars(
            select(Budget).where(Budget.model == model).order_by(Budget.scope, Budget.team_id, Budget.user_id)
        )
    ).all()
    teams = await team_names(litellm_db, {r.team_id for r in rules if r.team_id})
    keys = await keys_named(litellm_db, {r.key_hash for r in rules if r.key_hash})
    return {"budgets": [_serialize(r, teams, keys) for r in rules]}


@router.put("/api/admin/model-budgets")
async def save_budget(
    body: BudgetBody,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict | None:
    """Create or replace the budget for this model and subject. An empty default is no budget."""
    if body.is_default and body.budget is None:
        await db.execute(delete(Budget).filter_by(**body.subject))
        await db.commit()
        return None
    values = {"nanos": None if body.budget is None else int(body.budget * DOLLAR), "updated_by": user.user_id}
    rule = (
        await db.scalars(
            insert(Budget)
            .values(id=uuid.uuid4(), **body.subject, **values)
            .on_conflict_do_update(
                constraint="uq_custom_model_budget_subject", set_=values | {"updated_at": func.now()}
            )
            .returning(Budget),
            execution_options={"populate_existing": True},
        )
    ).one()
    await db.commit()
    teams = await team_names(litellm_db, {rule.team_id} - {""})
    return _serialize(rule, teams, await keys_named(litellm_db, {rule.key_hash} - {""}))


@router.delete("/api/admin/model-budgets/{rule_id}")
async def delete_budget(
    rule_id: uuid.UUID, user: CustomUser = Depends(require_super_user), db: AsyncSession = Depends(get_db)
) -> dict:
    deleted = await db.scalar(delete(Budget).where(Budget.id == rule_id).returning(Budget.id))
    await db.commit()
    if deleted is None:
        raise HTTPException(status_code=404, detail="Budget not found")
    return {"deleted": True, "id": str(rule_id)}


# ─── Spend beside the budgets that apply ──────────────────────


@dataclass(frozen=True)
class _Shown:
    """One subject of a page."""

    subject: Subject
    caller: Caller  # finds the subject's rules
    team_alias: str | None = None
    key_alias: str | None = None
    has_spend: bool = True


# No user has this id, so it finds the budget of a member without an exception.
_ANY_MEMBER = "\x00"


def _of_team(team_id: str, alias: str | None) -> _Shown:
    return _Shown(Subject("team", team_id), Caller(user_id="", team_id=team_id, key_hash=""), alias)


def _of_member(team_id: str, alias: str | None, user_id: str) -> _Shown:
    caller = Caller(user_id=user_id or _ANY_MEMBER, team_id=team_id, key_hash="")
    return _Shown(Subject("team_user", team_id, user_id), caller, alias, has_spend=bool(user_id))


async def _with_spend(db: AsyncSession, rules: Iterable[Budget], shown: list[_Shown]) -> dict:
    """What a page shows. Subjects without any budget are left out."""
    by_model = defaultdict(list)
    for rule in rules:
        by_model[rule.model].append(rule)
    applied: list[tuple[_Shown, dict[str, Budget]]] = []
    for one in shown:
        found = {model: pick(of_model, one.caller).get(one.subject.scope) for model, of_model in by_model.items()}
        if found := {model: rule for model, rule in found.items() if rule is not None}:
            applied.append((one, found))
    month, ends_at = months(datetime.now(UTC), 1)[0]
    spent = await spend_of(db, month, {one.subject for one, _ in applied if one.has_spend})
    subjects = []
    for one, budgets in applied:
        of_subject = spent.get(one.subject, {})
        totals = of_subject | {ALL_MODELS: sum(of_subject.values())}
        models = sorted(budgets.keys() | of_subject.keys(), key=lambda model: (model != ALL_MODELS, model))
        subjects.append(
            one.subject._asdict()
            | {
                "team_alias": one.team_alias,
                "key_alias": one.key_alias,
                "models": [
                    {
                        "model": model,
                        "spent": _dollars(totals.get(model, 0)) if one.has_spend else None,
                        "budget": _dollars(rule.nanos) if rule else None,
                        "source": source_of(rule) if rule else None,
                        "rule_id": str(rule.id) if rule else None,
                    }
                    for model in models
                    for rule in [budgets.get(model)]
                ],
            }
        )
    starts_again = datetime.fromtimestamp(ends_at, schedule_tz()).date()
    return {"month": month, "starts_again": starts_again.isoformat(), "subjects": subjects}


async def _keys_and_teams(litellm_db: AsyncSession, user_id: str) -> tuple[dict[str, str | None], dict]:
    """The alias of each key, and of each team the user is in or has a key of."""
    keys = (
        await litellm_db.execute(
            text(
                'SELECT token, key_alias, team_id FROM "LiteLLM_VerificationToken" '
                "WHERE user_id = :user_id ORDER BY key_alias, token"
            ),
            {"user_id": user_id},
        )
    ).all()
    memberships = await litellm_db.execute(
        text('SELECT team_id FROM "LiteLLM_TeamMembership" WHERE user_id = :user_id'), {"user_id": user_id}
    )
    teams = sorted({r.team_id for r in memberships} | {k.team_id for k in keys if k.team_id})
    aliases = await team_names(litellm_db, set(teams))
    return {k.token: k.key_alias for k in keys}, {team: aliases.get(team) for team in teams}


async def _rules_for(db: AsyncSession, user_id: str, teams: Iterable[str], keys: Iterable[str]) -> list[Budget]:
    where = (
        Budget.user_id.in_(["", user_id]),
        Budget.team_id.in_(["", *teams]),
        Budget.key_hash.in_(["", *keys]),
    )
    return list(await db.scalars(select(Budget).where(*where)))


async def _user_page(db: AsyncSession, user_id: str, keys: dict, teams: dict) -> dict:
    shown = [_Shown(Subject("user", user_id=user_id), Caller(user_id=user_id, team_id="", key_hash=""))]
    for team, alias in teams.items():
        shown += [_of_member(team, alias, user_id), _of_team(team, alias)]
    for key, alias in keys.items():
        caller = Caller(user_id="", team_id="", key_hash=key)
        shown.append(_Shown(Subject("key", key_hash=key), caller, key_alias=alias))
    return await _with_spend(db, await _rules_for(db, user_id, teams, keys), shown)


async def _team_page(db: AsyncSession, litellm_db: AsyncSession, team_id: str) -> dict:
    """The team, the budget of each member, and the members with a budget of their own."""
    alias = (await team_names(litellm_db, {team_id})).get(team_id)
    of_team = Budget.scope.in_(["team", "team_user"]), Budget.team_id.in_(["", team_id])
    rules = list(await db.scalars(select(Budget).where(*of_team)))
    members = ["", *sorted({r.user_id for r in rules if r.user_id})]
    shown = [_of_team(team_id, alias), *(_of_member(team_id, alias, user_id) for user_id in members)]
    return await _with_spend(db, rules, shown)


@router.get("/api/admin/model-budgets/applied")
async def list_applied(
    user_id: str | None = Query(None, min_length=1, max_length=256),
    team_id: str | None = Query(None, min_length=1, max_length=256),
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    if (user_id is None) == (team_id is None):
        raise HTTPException(status_code=422, detail="Give either user_id or team_id")
    if user_id is not None:
        return await _user_page(db, user_id, *await _keys_and_teams(litellm_db, user_id))
    return await _team_page(db, litellm_db, team_id)


@router.get("/api/me/model-budgets")
async def list_mine(
    team_id: str | None = Query(None, min_length=1, max_length=256),
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """The user's personal keys together and each of their keys, or with ``team_id`` that team and the user in it.

    A big team is added up only where it is shown.
    """
    user_id = user.litellm_user_id or user.user_id
    keys, teams = await _keys_and_teams(litellm_db, user_id)
    if team_id is None:
        return await _user_page(db, user_id, keys, {})
    if team_id not in teams:
        raise HTTPException(status_code=403, detail="해당 팀의 멤버가 아닙니다.")
    shown = [_of_team(team_id, teams[team_id]), _of_member(team_id, teams[team_id], user_id)]
    return await _with_spend(db, await _rules_for(db, user_id, [team_id], []), shown)

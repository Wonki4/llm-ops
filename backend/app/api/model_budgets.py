"""Budgets the inference gateway enforces, with what was spent beside them.

They are set through ``subject_limits``. A user can read those that apply to them, their keys
and their teams. Money is in dollars here, and in nano-dollars in the rules.
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import get_current_user
from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_user import CustomUser
from app.db.session import get_db, get_litellm_db
from app.services.access_group_settings import granted_to
from app.services.budget_periods import MONTH, window
from app.services.model_budgets import ALL_MODELS, Subject, dollars, in_total, raises, spent_in
from app.services.model_rate_limits import Caller, pick, source_of, team_names
from app.services.personal_raises import raises_of
from app.services.subject_limits import period_of, window_of

router = APIRouter(tags=["model-budgets"])


# ─── Spend beside the budgets that apply ──────────────────────


@dataclass(frozen=True)
class _Shown:
    """One subject of a page."""

    subject: Subject
    caller: Caller  # finds the subject's rules
    team_alias: str | None = None
    key_alias: str | None = None
    owner: Caller | None = None  # the person, whose total may leave models out


async def _with_spend(
    db: AsyncSession, rules: Iterable[Budget], shown: list[_Shown], raised: dict[Subject, int] | None = None
) -> dict:
    """What a page shows, each budget with the spend of its own period. Subjects without any budget are left out.

    ``raised`` are team members, without a word that it is for a time only.
    """
    by_model = defaultdict(list)
    for rule in rules:
        by_model[rule.model].append(rule)

    def applied_to(caller: Caller, scope: str) -> dict[str, Budget]:
        found = {model: pick(of_model, caller).get(scope) for model, of_model in by_model.items()}
        return {model: rule for model, rule in found.items() if rule is not None}

    applied = [(one, found) for one in shown if (found := applied_to(one.caller, one.subject.scope))]
    at = datetime.now(UTC)
    month = window(MONTH, None, at)
    asked = {(one.subject, month) for one, _ in applied}
    asked |= {(one.subject, window_of(rule, at)) for one, budgets in applied for rule in budgets.values()}
    spent = await spent_in(db, asked)
    people = [one.subject.user_id for one, _ in applied if one.subject.scope == "user"]
    more = await raises_of(db, at, people) if people else {}
    subjects = []
    for one, budgets in applied:
        without = []
        if one.owner and ALL_MODELS in budgets and not budgets[ALL_MODELS].key_hash:
            theirs = applied_to(one.owner, "user")
            without = sorted(model for model, rule in theirs.items() if rule.outside_total)
        amounts = {model: rule.nanos for model, rule in budgets.items()}
        if amounts.get(ALL_MODELS) is not None:
            amounts[ALL_MODELS] = max(amounts[ALL_MODELS], (raised or {}).get(one.subject, 0))
        models = sorted(
            budgets.keys() | spent[one.subject, month].keys(), key=lambda model: (model != ALL_MODELS, model)
        )
        rows = []
        for model in models:
            rule = budgets.get(model)
            of_time = window_of(rule, at)
            used = spent[one.subject, of_time]
            until, lifted = None, more.get((one.subject.user_id, model)) if one.subject.scope == "user" else None
            if lifted and lifted.lifts(amounts.get(model), of_time):
                amounts[model], until = lifted.nanos, of_time.shown()["end"]
            rows.append(
                {
                    "model": model,
                    "spent": dollars(in_total(used, without) if model == ALL_MODELS else used.get(model, 0)),
                    "without": without if model == ALL_MODELS else [],
                    "budget": dollars(amounts.get(model)),
                    "raised_until": until,
                    "period": period_of(rule),
                    "window": of_time.shown(),
                    "source": source_of(rule) if rule else None,
                    "rule_id": str(rule.id) if rule else None,
                }
            )
        subjects.append(
            one.subject._asdict()
            | {"team_alias": one.team_alias, "key_alias": one.key_alias, "models": rows}
        )
    return {"subjects": subjects}


async def _keys_and_teams(
    litellm_db: AsyncSession, user_id: str
) -> tuple[dict[str, tuple[str | None, str | None]], dict[str, str | None]]:
    """The alias and the team of each key, and the alias of each team the user is in or has a key of."""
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
    return {k.token: (k.key_alias, k.team_id) for k in keys}, {team: aliases.get(team) for team in teams}


async def _rules_for(
    db: AsyncSession, user_id: str, teams_or_groups: Iterable[str], keys: Iterable[str]
) -> list[Budget]:
    where = (
        Budget.user_id.in_(["", user_id]),
        Budget.team_id.in_(["", *teams_or_groups]),
        Budget.key_hash.in_(["", *keys]),
    )
    return list(await db.scalars(select(Budget).where(*where)))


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
        groups = tuple((await granted_to(litellm_db, [user_id])).get(user_id, ()))
        person = Caller(user_id=user_id, team_id="", key_hash="", groups=groups)
        shown = [_Shown(Subject("user", user_id=user_id), person, owner=person)]
        for key, (alias, team) in keys.items():
            caller = Caller(user_id="", team_id="", key_hash=key)
            of_person = None if team else person
            shown.append(_Shown(Subject("key", key_hash=key), caller, key_alias=alias, owner=of_person))
        return await _with_spend(db, await _rules_for(db, user_id, groups, keys), shown)
    if team_id not in teams:
        raise HTTPException(status_code=403, detail="You are not a member of this team")
    alias = teams[team_id]
    member = Caller(user_id=user_id, team_id=team_id, key_hash="")
    shown = [
        _Shown(Subject("team", team_id), Caller(user_id="", team_id=team_id, key_hash=""), alias),
        _Shown(Subject("team_user", team_id, user_id), member, alias),
    ]
    return await _with_spend(db, await _rules_for(db, user_id, [team_id], []), shown, await raises(db, team_id))

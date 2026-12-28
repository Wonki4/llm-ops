"""Who has budgets or limits of their own: the members of one team, and everyone."""

from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any, NamedTuple

from sqlalchemy import func, or_, select, text, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.custom_member_budget_boost import CustomMemberBudgetBoost as Boost
from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_model_rate_limit import CustomModelRateLimit as RateLimit
from app.services.access_group_settings import GROUP, groups_of
from app.services.litellm_totals import Totals, members_totals, members_with_own_values, totals_of
from app.services.member_budget_boost import active_boost
from app.services.model_budgets import ALL_MODELS, Subject, dollars, spent_in
from app.services.model_rate_limits import keys_named, team_names
from app.services.subject_limits import Found, rules_of, shown_boost, total_budget, total_rate


class Own(NamedTuple):
    models: int  # single models with a value
    total: bool  # a value over all models


async def subjects_with_own(db: AsyncSession, *where: Callable) -> dict[Subject, Own]:
    """Each subject with rules of its own."""
    tables = [
        select(t.scope, t.team_id, t.user_id, t.key_hash, t.model).where(*(condition(t) for condition in where))
        for t in (Budget, RateLimit)
    ]
    rules = union(*tables).subquery()
    names = (rules.c.scope, rules.c.team_id, rules.c.user_id, rules.c.key_hash)
    own = func.count().filter(rules.c.model != ALL_MODELS), func.bool_or(rules.c.model == ALL_MODELS)
    return {Subject(*row[:4]): Own(*row[4:]) for row in await db.execute(select(*names, *own).group_by(*names))}


class Known(NamedTuple):
    name: str | None
    has_page: bool  # the page of a user is found by the id in the portal, which may be another one


async def known_people(db: AsyncSession, user_ids: Iterable[str]) -> dict[str, Known]:
    """What the portal knows of each person, by their id in LiteLLM. Nothing of those who never signed in."""
    rows = await db.execute(
        text(
            "SELECT coalesce(litellm_user_id, user_id) AS id, user_id, display_name FROM custom_users "
            "WHERE coalesce(litellm_user_id, user_id) = ANY(:ids)"
        ),
        {"ids": list(user_ids)},
    )
    return {row.id: Known(row.display_name, row.user_id == row.id) for row in rows}


async def names_of(db: AsyncSession, user_ids: Iterable[str]) -> dict[str, str | None]:
    return {user_id: known.name for user_id, known in (await known_people(db, user_ids)).items()}


def _matches(search: str, *names: str | None) -> bool:
    return any(search.casefold() in name.casefold() for name in names if name)


async def list_members(
    db: AsyncSession, litellm_db: AsyncSession, team_id: str, search: str, page: int, page_size: int
) -> dict | None:
    """The members of a team who do not only follow the values of each member. None without such a team."""
    if await totals_of(litellm_db, Subject("team", team_id)) is None:
        return None
    of_a_member = [lambda t: t.scope == "team_user", lambda t: t.team_id == team_id, lambda t: t.user_id != ""]
    rules = await subjects_with_own(db, *of_a_member)
    models = {subject.user_id: own.models for subject, own in rules.items()}
    raised = select(Boost).where(Boost.team_id == team_id, Boost.status == "active")
    boosts = {boost.user_id: boost for boost in await db.scalars(raised)}
    asked = models.keys() | boosts.keys() | await members_with_own_values(litellm_db, team_id)
    totals = await members_totals(litellm_db, team_id, sorted(asked))
    names = await names_of(db, set(totals))
    found = sorted(user_id for user_id in totals if _matches(search, user_id, names.get(user_id)))
    shown = {user_id: Subject("team_user", team_id, user_id) for user_id in found[(page - 1) * page_size :][:page_size]}
    rules, at = await rules_of(db, Budget, shown.values(), ALL_MODELS), datetime.now(UTC)
    rates = await rules_of(db, RateLimit, shown.values(), ALL_MODELS)
    budgets = {
        user_id: total_budget(
            subject, totals[user_id], rules[subject].get(ALL_MODELS, Found()), boosts.get(user_id), at
        )
        for user_id, subject in shown.items()
    }
    spent = await spent_in(db, [(subject, budgets[user_id]["window"]) for user_id, subject in shown.items()])
    items = []
    for user_id, subject in shown.items():
        budget = budgets[user_id]
        rate = total_rate(totals[user_id], rates[subject].get(ALL_MODELS, Found()))
        items.append(
            {
                "user_id": user_id,
                "name": names.get(user_id),
                "spent": dollars(sum(spent[subject, budget["window"]].values())),
                "budget": budget["budget"],
                "period": budget["period"],
                "window": budget["window"].shown(),
                "tpm": rate["tpm"],
                "rpm": rate["rpm"],
                "models": models.get(user_id, 0),
                "boost": shown_boost(boosts.get(user_id)),
            }
        )
    return {"total": len(found), "items": items}


async def list_own(
    db: AsyncSession, litellm_db: AsyncSession, scope: str | None, search: str, page: int, page_size: int
) -> dict:
    """Every subject with new budgets or limits of its own. Teams and keys that are gone are left out.

    So are access groups: they are few, and have a screen of their own.
    """
    where = [lambda t: or_(t.team_id != "", t.user_id != "", t.key_hash != ""), lambda t: t.scope != GROUP]
    if scope:
        where.append(lambda t: t.scope == scope)
    subjects = await subjects_with_own(db, *where)
    teams = await team_names(litellm_db, {s.team_id for s in subjects if s.team_id})
    keys = await keys_named(litellm_db, {s.key_hash for s in subjects if s.key_hash})
    people = await names_of(db, {s.user_id for s in subjects if s.user_id})
    items = []
    for subject, own in subjects.items():
        if (subject.team_id and subject.team_id not in teams) or (subject.key_hash and subject.key_hash not in keys):
            continue
        alias, owner = keys.get(subject.key_hash, (None, None))
        item = subject._asdict() | {
            "team_alias": teams.get(subject.team_id),
            "name": people.get(subject.user_id),
            "key_alias": alias,
            "key_owner": owner,
            **own._asdict(),
        }
        if _matches(search, *(value for value in item.values() if isinstance(value, str) and value != subject.scope)):
            items.append(item)
    items.sort(key=_order)
    in_page = items[(page - 1) * page_size :][:page_size]
    applied = await _over_all_models(db, litellm_db, [_subject_of(item) for item in in_page])
    return {"total": len(items), "items": [item | applied[_subject_of(item)] for item in in_page]}


def _subject_of(item: dict) -> Subject:
    return Subject(*(item[name] for name in Subject._fields))


async def _over_all_models(
    db: AsyncSession, litellm_db: AsyncSession, subjects: list[Subject]
) -> dict[Subject, dict[str, Any]]:
    """What applies to each over all models, as the first row of its own table says."""
    people = [s.user_id for s in subjects if s.scope == "user"]
    groups = await groups_of(db, litellm_db, people) if people else {}
    budgets, rates = [await rules_of(db, table, subjects, ALL_MODELS, groups) for table in (Budget, RateLimit)]
    found, at = {}, datetime.now(UTC)
    for subject in subjects:
        now = await totals_of(litellm_db, subject) or Totals(subject.user_id)  # someone who left the team
        boost = await active_boost(db, subject.team_id, subject.user_id) if now.common else None
        budget = total_budget(subject, now, budgets[subject].get(ALL_MODELS, Found()), boost, at)
        rate = total_rate(now, rates[subject].get(ALL_MODELS, Found()))
        found[subject] = {name: budget[name] for name in ("budget", "period", "own_budget")}
        found[subject] |= {name: rate[name] for name in ("tpm", "rpm", "own_rate")}
    return found


_ORDER = ("user", "team", "team_user", "key")


def _order(item: dict) -> tuple:
    names = item["team_alias"] or item["team_id"], item["user_id"], item["key_owner"] or "", item["key_alias"] or ""
    return _ORDER.index(item["scope"]), *names

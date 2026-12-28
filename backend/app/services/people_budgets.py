"""The budgets of people: how full they are, who is out of one or nearly, and where their values come from.

Only what personal keys spend counts. LiteLLM may hold an older budget of a person, which counts their team
keys too. Whichever is fuller stops them first, so that is the one shown.
"""

from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import NamedTuple

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_model_rate_limit import CustomModelRateLimit as RateLimit
from app.services.access_group_settings import GROUP
from app.services.budget_periods import MONTH, Window, known_period, window
from app.services.group_members import people_called
from app.services.group_values import by_size
from app.services.litellm_totals import Totals, people_totals
from app.services.model_budgets import (
    ALL_MODELS,
    DOLLAR,
    Subject,
    dollars,
    in_total,
    people_over,
    people_spent,
    spent_in,
)
from app.services.own_limits import known_people, subjects_with_own
from app.services.personal_access import NO_DEFAULT_MODELS, grant_entries, has_grant
from app.services.personal_raises import Raise, raises_of
from app.services.subject_limits import Found, outside_total, rules_of, total_rate, window_of

NEAR = 0.8  # of a budget

_USERS = '"LiteLLM_UserTable"'
_HAS_ACCESS = f"NOT COALESCE(models, '{{}}') <@ ARRAY['{NO_DEFAULT_MODELS}', '']"  # as personal_access.has_grant


def _now() -> datetime:
    return datetime.now(UTC)


class Held(NamedTuple):
    """One budget of a person, and what is spent of it."""

    model: str
    source: str  # own | group | default | litellm
    group: str | None
    spent: int  # nano-dollars, as the amount
    nanos: int
    period: str | None
    window: Window | None
    is_raised: bool = False  # until the window ends

    @property
    def share(self) -> float | None:
        """How full it is. A budget of nothing was meant to stop them, so it is not a used up one."""
        return self.spent / self.nanos if self.nanos else None


class Crowded(NamedTuple):
    user_id: str
    share: float
    models: list[str]  # their access in LiteLLM


def _source(rule: Budget | RateLimit) -> tuple[str, str | None]:
    if rule.scope == GROUP:
        return "group", rule.team_id
    return ("own" if rule.user_id else "default"), None


def _held(model: str, rule: Budget | None, spent: int, of_time: Window, more: Raise | None) -> Held | None:
    """A rule with what is spent of it. None where nothing is held against the spend."""
    if rule is None or rule.nanos is None:
        return None
    is_raised = more is not None and more.lifts(rule.nanos, of_time)
    nanos = more.nanos if is_raised else rule.nanos
    return Held(model, *_source(rule), spent, nanos, rule.period, of_time, is_raised)


def _old(now: Totals, at: datetime) -> Held | None:
    """The budget LiteLLM has for the person. Once its date is over it starts again, within minutes."""
    if now.budget is None:
        return None
    is_over = now.resets_at is not None and now.resets_at.replace(tzinfo=UTC) <= at
    spent = 0 if is_over else round((now.spent or 0) * DOLLAR)
    nanos = round(now.budget * DOLLAR)
    return Held(ALL_MODELS, "litellm", None, spent, nanos, known_period(now.duration), now.window(at))


def _shown(total: Held | None, single: Iterable[Held], old: Held | None) -> Held | None:
    """The budget that stops the person first. One of nothing does so already, if it is over all models."""
    for held in (total, old):
        if held and held.share is None:
            return held
    return max((h for h in (total, old, *single) if h and h.share is not None), key=lambda h: h.share, default=None)


# ─── A few people, with all there is to say ───────────────────


def _budget(held: Held | None, spent: int, month: Window) -> dict:
    """For the screens. Without a budget it is what was spent this month."""
    if held is None:
        shown = {"spent": dollars(spent), "budget": None, "period": None, "window": month.shown()}
        return shown | {"source": None, "group": None, "raised_until": None}
    return {
        "spent": dollars(held.spent),
        "budget": dollars(held.nanos),
        "period": held.period,
        "window": held.window and held.window.shown(),
        "source": held.source,
        "group": held.group,
        "raised_until": held.window.shown()["end"] if held.is_raised else None,
    }


async def people_rows(
    db: AsyncSession, litellm_db: AsyncSession, user_ids: Iterable[str], at: datetime | None = None
) -> dict[str, dict]:
    """The fullest budget of each person, their TPM and RPM, and where these come from."""
    people, at = {user_id: Subject("user", user_id=user_id) for user_id in user_ids}, at or _now()
    totals = await people_totals(litellm_db, people)
    groups = {user_id: grant_entries(now.models) for user_id, now in totals.items()}
    budgets = await rules_of(db, Budget, people.values(), groups=groups)
    rates = await rules_of(db, RateLimit, people.values(), groups=groups)
    raises = await raises_of(db, at, people)
    known, month = await known_people(db, people), window(MONTH, None, at)
    asked = {(person, month) for person in people.values()}
    asked |= {(p, window_of(found.applied, at)) for p in people.values() for found in budgets[p].values()}
    spent = await spent_in(db, asked)
    without = {person: outside_total(budgets[person]) for person in people.values()}

    def held(person: Subject, model: str, found: Found) -> Held | None:
        of_time = window_of(found.applied, at)
        by_model = spent[person, of_time]
        nanos = in_total(by_model, without[person]) if model == ALL_MODELS else by_model.get(model, 0)
        return _held(model, found.applied, nanos, of_time, raises.get((person.user_id, model)))

    rows = {}
    for user_id, person in people.items():
        now = totals.get(user_id, Totals(user_id))
        single = {model: held(person, model, found) for model, found in budgets[person].items()}
        total = single.pop(ALL_MODELS, None)
        this_month, old = in_total(spent[person, month], without[person]), _old(now, at)
        first = _shown(total, filter(None, single.values()), old)
        full = {
            "models": sorted(m for m, one in single.items() if one and (one.share or 0) >= 1),
            "old": old is not None and old.spent >= old.nanos,
        }
        of_rate = rates[person].get(ALL_MODELS, Found())
        rate = total_rate(now, of_rate)
        row = _budget(first, this_month, month)
        for rule in (budgets[person].get(ALL_MODELS, Found()), of_rate):
            if row["source"] is None and rule.applied:
                row["source"], row["group"] = _source(rule.applied)
        if row["source"] is None and (rate["tpm"], rate["rpm"]) != (None, None):
            row["source"] = "litellm"
        rows[user_id] = row | {
            "user_id": user_id,
            "name": known[user_id].name if user_id in known else None,
            "has_page": user_id in known and known[user_id].has_page,
            "access": has_grant(now.models),
            "own": any(found.own for of_kind in (budgets, rates) for found in of_kind[person].values()),
            "model": first.model if first else ALL_MODELS,
            "share": first and first.share,
            "tpm": rate["tpm"],
            "rpm": rate["rpm"],
            "total": _budget(total, this_month, month),
            "also_used_up": full if any(full.values()) else None,  # beside the total
        }
    return rows


# ─── Everybody who is nearly out ──────────────────────────────


async def _near_an_old_budget(litellm_db: AsyncSession, at: datetime) -> list[str]:
    rows = await litellm_db.scalars(
        text(
            f"SELECT user_id FROM {_USERS} WHERE max_budget > 0 AND spend >= :near * max_budget "
            "AND (budget_reset_at IS NULL OR budget_reset_at > :at)"
        ),
        {"near": NEAR * 0.999, "at": at.astimezone(UTC).replace(tzinfo=None)},  # rounded here as everywhere
    )
    return list(rows)


async def crowded(db: AsyncSession, litellm_db: AsyncSession, at: datetime | None = None) -> list[Crowded]:
    """Everybody with personal access who spent ``NEAR`` of a budget or more, the fullest first.

    It asks for those who spent enough for the smallest budget somebody could have, and looks at them only. What
    is outside the total of someone is taken off after that, as it only makes the total smaller.
    """
    at = at or _now()
    rules = {
        (rule.scope, rule.team_id, rule.user_id, rule.model): rule
        for rule in await db.scalars(select(Budget).where(Budget.scope.in_(["user", GROUP])))
    }
    of_groups: dict[str, dict[str, Budget]] = defaultdict(dict)
    for (scope, group, _, model), rule in rules.items():
        if scope == GROUP:
            of_groups[model][group] = rule
    places = {model: {name: i for i, name in enumerate(by_size(found))} for model, found in of_groups.items()}
    windows = {rule.id: window_of(rule, at) for rule in rules.values()}  # once each, not once for every person
    raises = await raises_of(db, at)
    people: dict[str, Totals] = {}
    groups: dict[str, list[str]] = {}  # of those with personal access

    async def look_up(user_ids: set[str]) -> None:
        new = user_ids - people.keys()
        people.update(await people_totals(litellm_db, new) if new else {})
        for user_id in new & people.keys():
            if has_grant(people[user_id].models):
                groups[user_id] = grant_entries(people[user_id].models)

    def applied(user_id: str, model: str) -> tuple[Budget | None, Window | None]:
        """The rule that counts for someone with access, and the time it is about."""
        if user_id not in groups:
            return None, None
        rule = rules.get(("user", "", user_id, model))
        if rule is None:
            place = places.get(model, {})
            if theirs := [name for name in groups[user_id] if name in place]:
                rule = of_groups[model][min(theirs, key=place.__getitem__)]
            else:
                rule = rules.get(("user", "", "", model))
        return rule, rule and windows[rule.id]

    least: dict[Window, dict[str, int]] = defaultdict(dict)
    own: dict[Window, dict[tuple[str, str], int]] = defaultdict(dict)
    for (_, _, user_id, model), rule in rules.items():
        if not rule.nanos:
            continue
        of_time, enough = windows[rule.id], int(rule.nanos * NEAR)
        if user_id:
            own[of_time][user_id, model] = enough
        else:
            least[of_time][model] = min(least[of_time].get(model, enough), enough)
    # Who has more for this period may have a budget of nothing without it, which nobody is asked for above.
    await look_up({user_id for user_id, _ in raises})
    for (user_id, model), more in raises.items():
        rule, of_time = applied(user_id, model)
        if rule and more.lifts(rule.nanos, of_time):
            own[of_time][user_id, model] = int(more.nanos * NEAR)
    spent = {
        (*who, of_time): nanos
        for of_time in least.keys() | own.keys()
        for who, nanos in (await people_over(db, of_time, least[of_time], own[of_time])).items()
    }
    await look_up({*await _near_an_old_budget(litellm_db, at), *(user_id for user_id, *_ in spent)})
    by_whom: dict[tuple[str, str], set[str]] = defaultdict(set)  # who takes which models out of the total
    for (scope, group, user_id, model), rule in rules.items():
        if rule.outside_total:
            by_whom[scope, group or user_id].add(model)
    without: dict[Window, dict[str, list[str]]] = defaultdict(dict)
    for user_id, model, of_time in spent if by_whom else ():
        if model == ALL_MODELS and applied(user_id, model)[1] == of_time:
            who = [("user", ""), ("user", user_id), *((GROUP, name) for name in groups[user_id])]
            perhaps = set().union(*(by_whom[one] for one in who if one in by_whom))
            if theirs := [m for m in perhaps if applied(user_id, m)[0].outside_total]:
                without[of_time][user_id] = theirs
    for of_time, models in without.items():
        for (user_id, _), nanos in (await people_spent(db, of_time, models)).items():
            spent[user_id, ALL_MODELS, of_time] -= nanos
    held: dict[str, list[Held]] = defaultdict(list)
    for (user_id, model, of_time), nanos in spent.items():
        rule, its_time = applied(user_id, model)
        if its_time == of_time and (one := _held(model, rule, nanos, of_time, raises.get((user_id, model)))):
            held[user_id].append(one)
    found = []
    for user_id in groups:
        # What is spent is among the others. This one says whether nothing is allowed at all.
        rule, of_time = applied(user_id, ALL_MODELS)
        total = _held(ALL_MODELS, rule, 0, of_time, raises.get((user_id, ALL_MODELS)))
        first = _shown(total, held[user_id], _old(people[user_id], at))
        if first and (first.share or 0) >= NEAR:
            found.append(Crowded(user_id, first.share, people[user_id].models))
    return sorted(found, key=lambda c: (-c.share, c.user_id))


# ─── The list ─────────────────────────────────────────────────


async def _with_own(db: AsyncSession) -> set[str]:
    return {s.user_id for s in await subjects_with_own(db, lambda t: t.scope == "user", lambda t: t.user_id != "")}


async def _page_of_all(
    db: AsyncSession, litellm_db: AsyncSession, group: str, search: str, page: int, page_size: int
) -> tuple[int, list[str]]:
    who, values = f"FROM {_USERS} WHERE {_HAS_ACCESS}", {}
    if group:
        who += " AND :group = ANY(models)"
        values["group"] = group
    if search:
        who += " AND (strpos(lower(user_id), lower(:search)) > 0 OR user_id = ANY(:known))"
        values |= {"search": search, "known": await people_called(db, search)}
    total = await litellm_db.scalar(text(f"SELECT count(*) {who}"), values)
    ids = await litellm_db.scalars(
        text(f"SELECT user_id {who} ORDER BY user_id LIMIT :size OFFSET :before"),
        values | {"size": page_size, "before": (page - 1) * page_size},
    )
    return total, list(ids)


async def list_people(
    db: AsyncSession,
    litellm_db: AsyncSession,
    *,
    state: str | None = None,
    group: str = "",
    search: str = "",
    page: int = 1,
    page_size: int = 20,
) -> dict:
    """One page of the people with personal access, or of those who are ``near`` the end of a budget, have
    ``used_up`` one, or have values of their ``own``. The last ones are also listed without access."""
    if state is None:
        total, ids = await _page_of_all(db, litellm_db, group, search, page, page_size)
    else:
        if state == "own":
            ids = sorted(await _with_own(db))
            models = {u: now.models for u, now in (await people_totals(litellm_db, ids)).items()} if group else {}
        else:
            found = [c for c in await crowded(db, litellm_db) if state == "near" or c.share >= 1]
            ids, models = [c.user_id for c in found], {c.user_id: c.models for c in found}
        if group:
            ids = [user_id for user_id in ids if group in models.get(user_id, ())]
        if search:
            known = set(await people_called(db, search))
            ids = [user_id for user_id in ids if user_id in known or search.casefold() in user_id.casefold()]
        total, ids = len(ids), ids[(page - 1) * page_size :][:page_size]
    rows = await people_rows(db, litellm_db, ids)
    return {"total": total, "items": [rows[user_id] for user_id in ids]}


async def count_people(db: AsyncSession, litellm_db: AsyncSession) -> dict[str, int]:
    shares = [c.share for c in await crowded(db, litellm_db)]
    return {"near": len(shares), "used_up": sum(share >= 1 for share in shares), "own": len(await _with_own(db))}

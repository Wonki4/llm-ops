"""The budgets and limits of one subject, as one table with a row per model.

A subject is a person's personal keys, a team, each of its members, one member, a key, the default
of one of these, or each person of an access group. Money is in dollars here, and in nano-dollars
in the rules.
"""

import logging
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, NamedTuple, TypeVar

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, func, or_, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.litellm import LiteLLMClient
from app.db.models.custom_member_budget_boost import CustomMemberBudgetBoost
from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_model_rate_limit import CustomModelRateLimit as RateLimit
from app.services.access_group_settings import GROUP, granted_to
from app.services.budget_periods import DAY, HOURS, MONTH, MOST_DAYS, WEEK, Window, counts_days, is_period, window
from app.services.group_values import largest, parts
from app.services.litellm_totals import (
    NO_BUDGET,
    NO_RATE,
    UNCHANGED,
    Totals,
    give_member,
    in_litellm,
    keeps_budget,
    limit_or_none,
    members_totals,
    members_with_own_values,
    new_period,
    start_with,
    totals_of,
    write_totals,
)
from app.services.member_budget_boost import active_boost
from app.services.model_budgets import ALL_MODELS, DOLLAR, Subject, dollars, in_total, spent_in
from app.services.model_prices import has_price
from app.services.model_rate_limits import Served, served_models
from app.services.personal_access import ALL_PROXY_MODELS, access_groups_from_model_info, expand_grant
from app.services.personal_raises import Raise, drop_raises, put_raise, raises_of
from app.services.portal_keys import default_rate_limits, hold_only_gateway, is_only_gateway

logger = logging.getLogger(__name__)

_ALL_TEAM_MODELS = "all-team-models"
_RAISED = "The total budget cannot be changed while it is raised for a time. Cancel the raise first."
_NOT_OUTSIDE = "Only people and access groups can have models outside the total"
_TOTAL_OUTSIDE = "The total of all models cannot be outside itself"


class Change(BaseModel):
    """What one row becomes. A value that is not sent stays, null is no limit."""

    model: str = Field(min_length=1, max_length=256)
    budget: Decimal | None = Field(None, ge=0, lt=NO_BUDGET, decimal_places=2)
    period: str | None = None  # of the budget. Not sent, it stays, and a new budget is for a month.
    tpm: int | None = Field(None, ge=1, lt=NO_RATE)
    rpm: int | None = Field(None, ge=1, lt=NO_RATE)
    outside_total: bool | None = None  # whether the total of all models leaves the model out. None: as it is.
    reset: bool = False  # remove the subject's own values

    @model_validator(mode="after")
    def _says_something(self) -> "Change":
        if ("tpm" in self.model_fields_set) != ("rpm" in self.model_fields_set):
            raise ValueError("tpm and rpm are one limit, send both")
        if self.reset == (self.has_budget or self.has_rate or self.outside_total is not None):
            raise ValueError("send either values or reset")
        if "period" in self.model_fields_set and not self.has_budget:
            raise ValueError("send a period with its budget")
        if self.period is not None and not is_period(self.period):
            hours = ", ".join(f"{h}h" for h in HOURS)
            raise ValueError(f"a period is 1mo, 7d, 1d, 2d to {MOST_DAYS}d without 30d, or one of {hours}")
        return self

    @property
    def has_budget(self) -> bool:
        return "budget" in self.model_fields_set

    @property
    def has_rate(self) -> bool:
        return "tpm" in self.model_fields_set


# ─── The rules behind a table ─────────────────────────────────

R = TypeVar("R", Budget, RateLimit)


class Found(NamedTuple):
    own: Any = None
    other: Any = None  # what applies without the own rule

    @property
    def applied(self) -> Any:
        return self.own or self.other


def outside_total(budgets: Mapping[str, Found]) -> frozenset[str]:
    """The models a person's total leaves out, by the budget that applies to each."""
    return frozenset(model for model, found in budgets.items() if found.applied and found.applied.outside_total)


def _behind(subject: Subject) -> list[Subject]:
    """Those whose rules apply to the subject without its own and without a group's, the closest first."""
    line = [Subject("team_user", subject.team_id)] if subject.scope == "team_user" and subject.user_id else []
    if any(subject[1:]):
        # The values of a group are for each person in it.
        line.append(Subject("user" if subject.scope == GROUP else subject.scope))
    return line


async def rules_of(
    db: AsyncSession,
    table: type[R],
    subjects: Iterable[Subject],
    model: str | None = None,
    groups: Mapping[str, Iterable[str]] | None = None,
) -> dict[Subject, dict[str, Found]]:
    """For each subject and model its own rule, and the one that applies without it.

    ``groups`` are the access groups of the people among the subjects, by user. The largest value of theirs applies.
    """
    subjects, in_groups = list(subjects), defaultdict(list)
    for subject in subjects:
        if subject.scope == "user" and subject.user_id:
            in_groups[subject] = [Subject(GROUP, name) for name in (groups or {}).get(subject.user_id, ())]
    names = tuple_(table.scope, table.team_id, table.user_id, table.key_hash)
    asked = {tuple(s) for subject in subjects for s in (subject, *in_groups[subject], *_behind(subject))}
    where = [names.in_(asked)]
    if model is not None:
        where.append(table.model == model)
    by_model: dict[str, dict[Subject, R]] = defaultdict(dict)
    for rule in await db.scalars(select(table).where(*where).execution_options(populate_existing=True)):
        by_model[rule.model][Subject(rule.scope, rule.team_id, rule.user_id, rule.key_hash)] = rule

    outside = await groups_outside(db, model) if table is RateLimit and any(in_groups.values()) else {}

    def other(subject: Subject, name: str) -> Any:
        rules = by_model[name]
        if of_groups := [rules[s] for s in in_groups[subject] if s in rules]:
            return largest(of_groups, outside.get(name, ()))
        return next((rules[s] for s in _behind(subject) if s in rules), None)

    return {
        subject: {name: Found(rules.get(subject), other(subject, name)) for name, rules in by_model.items()}
        for subject in subjects
    }


async def groups_outside(db: AsyncSession, model: str | None = None) -> dict[str, set[str]]:
    """The access groups that take a model out of the total of the people in them, by model."""
    where = [Budget.scope == GROUP, Budget.outside_total]
    if model is not None:
        where.append(Budget.model == model)
    found = defaultdict(set)
    for name, group in await db.execute(select(Budget.model, Budget.team_id).where(*where)):
        found[name].add(group)
    return found


async def _put(db: AsyncSession, table: type[R], subject: Subject, model: str, values: dict) -> None:
    await db.execute(
        insert(table)
        .values(id=uuid.uuid4(), model=model, **subject._asdict(), **values)
        .on_conflict_do_update(constraint=f"uq_{table.__tablename__}_subject", set_=values | {"updated_at": func.now()})
    )


async def _drop(db: AsyncSession, table: type[R], subject: Subject, model: str) -> None:
    await db.execute(delete(table).filter_by(model=model, **subject._asdict()))


# ─── The models of a subject ──────────────────────────────────


async def models_served(litellm: LiteLLMClient, *, fresh: bool = False) -> Served:
    if (served := await served_models(litellm, fresh=fresh)) is None:
        detail = "Could not read the models from LiteLLM. Try again later."
        raise HTTPException(status_code=502, detail=detail)
    return served


async def _team_models(litellm_db: AsyncSession, team_id: str, listed: list[str], groups: dict) -> set[str] | None:
    """The names a team may call. None is every model."""
    if not listed or ALL_PROXY_MODELS in listed:
        return None
    linked = await litellm_db.execute(
        text(
            'SELECT g.access_model_names AS names FROM "LiteLLM_TeamTable" t '
            'JOIN "LiteLLM_AccessGroupTable" g ON g.access_group_id = ANY(t.access_group_ids) WHERE t.team_id = :team'
        ),
        {"team": team_id},
    )
    return expand_grant(listed, access_groups=groups) | {name for row in linked for name in row.names or []}


async def _usable(litellm_db: AsyncSession, subject: Subject, now: Totals, served: Served) -> set[str]:
    """The served models this subject may call."""
    groups = access_groups_from_model_info(served.deployments)
    if not any(subject[1:]):
        allowed = None
    elif subject.scope == GROUP:
        allowed = set(groups.get(subject.team_id, ()))
    elif subject.scope == "user":
        allowed = expand_grant(now.models, access_groups=groups)
    elif subject.scope == "key" and now.models and _ALL_TEAM_MODELS not in now.models:
        allowed = expand_grant(now.models, access_groups=groups)
    elif subject.scope == "key" and not now.team_id:
        person = await totals_of(litellm_db, Subject("user", user_id=now.owner)) if now.owner else None
        allowed = expand_grant(person.models, access_groups=groups) if person else None
    else:
        team = await totals_of(litellm_db, Subject("team", now.team_id)) if subject.scope == "key" else now
        allowed = await _team_models(litellm_db, now.team_id, team.models if team else [], groups)
    names = set(served.names.models)
    return names if allowed is None else names & allowed


# ─── Reading ──────────────────────────────────────────────────


def period_of(rule: Budget | None) -> str | None:
    """None without a rule, and for "no limit"."""
    return rule.period if rule and rule.nanos is not None else None


def window_of(rule: Budget | None, at: datetime) -> Window:
    """What a rule adds the spend up over. Where nothing is held against it that is the month."""
    return window(rule.period, rule.since, at) if period_of(rule) else window(MONTH, None, at)


def _group_of(rule: Budget | RateLimit) -> str | None:
    return rule.team_id if rule.scope == GROUP else None


def _budget_of(found: Found, at: datetime) -> dict:
    applied = found.applied
    return {
        "budget": applied and dollars(applied.nanos),
        "period": period_of(applied),
        "window": window_of(applied, at),
        "own_budget": found.own is not None,
        "other_budget": found.other and dollars(found.other.nanos),
        "other_period": period_of(found.other),
        "outside_total": bool(applied and applied.outside_total),
        "other_outside_total": bool(found.other and found.other.outside_total),
        "budget_from": _group_of(found.other) if found.own is None and found.other else None,
    }


def _rate_of(found: Found) -> dict:
    applied = found.applied
    tpm_from, rpm_from = map(_group_of, parts(found.other)) if found.own is None and found.other else (None, None)
    return {
        "tpm": applied and applied.tpm,
        "rpm": applied and applied.rpm,
        "own_rate": found.own is not None,
        "other_tpm": found.other and found.other.tpm,
        "other_rpm": found.other and found.other.rpm,
        "tpm_from": tpm_from,
        "rpm_from": rpm_from,
    }


def total_rate(now: Totals, found: Found) -> dict:
    """The new TPM and RPM over all models, or LiteLLM's as long as no new ones apply."""
    row = _rate_of(found)
    if found.other is None and now.common:
        row["other_tpm"], row["other_rpm"] = now.common.rate
    if found == Found():
        row["tpm"], row["rpm"] = now.rate
        row["own_rate"] = now.own_rate
    return row


def total_budget(
    subject: Subject, now: Totals, found: Found, boost: CustomMemberBudgetBoost | None, at: datetime
) -> dict:
    """The new budget, or LiteLLM's as long as no new one applies, with what LiteLLM holds beside it."""
    row = _budget_of(found, at)
    held, counts = now.applied_budget, now.applied.window(at)
    if keeps_budget(subject):
        if found.other is None and now.common:
            row["other_budget"] = now.common.budget
            teams = now.common.window(at)
            row["other_period"] = teams and teams.period
        if found == Found():
            row["budget"] = boost.original_max_budget if boost else held
            row["own_budget"] = now.budget is not None or now.unlimited
            if row["budget"] is not None and counts:
                row |= {"period": counts.period, "window": counts}
    expected = {row["budget"], boost.boost_max_budget if boost else None}
    if held is None:
        state = "none"
    elif found == Found() and keeps_budget(subject):
        state = "only"
    elif keeps_budget(subject) and held in expected and counts == row["window"] and (now.spent or 0) < held:
        state = "same"
    else:
        state = "differs"
    # Whether giving up the subject's own values changes anything there.
    own = now.own_rate or (keeps_budget(subject) and (now.budget is not None or now.unlimited))
    tpm, rpm = now.rate
    # In LiteLLM's own words where it cannot be chosen here.
    period = counts.period if counts else now.applied.duration
    of_litellm = {"budget": held, "spent": now.spent, "period": period, "state": state, "own": own}
    of_litellm |= {"tpm": tpm, "rpm": rpm}
    return row | {"litellm": of_litellm}


def _restarts(subject: Subject, now: Totals, at: datetime) -> list[str]:
    """The periods for which LiteLLM forgets what it holds as spent when they are saved.

    A number of days starts today like "1d", unless it is the team's and a member goes back to that.
    """
    of_time = [window(period, None, at) for period in (MONTH, WEEK, DAY, *(f"{h}h" for h in HOURS))]
    teams = now.common and now.common.window(at)
    if teams and counts_days(teams.period):
        of_time.append(teams)
    return [w.period for w in of_time if keeps_budget(subject) and now.starts_again_for(w, at)]


def shown_boost(boost: CustomMemberBudgetBoost | None) -> dict | None:
    return boost and {"budget": boost.boost_max_budget, "expires_at": boost.expires_at.isoformat()}


async def read_table(
    db: AsyncSession, litellm_db: AsyncSession, litellm: LiteLLMClient, subject: Subject, *, editable: bool
) -> dict | None:
    """None when LiteLLM does not know the subject."""
    now = await _now(litellm_db, subject)
    if now is None:
        return None
    table = await _table(db, litellm_db, litellm, subject, now, datetime.now(UTC))
    rows = [row | {"window": row["window"].shown()} for row in table["rows"]]
    return table | {"editable": editable, "rows": rows}


async def _now(litellm_db: AsyncSession, subject: Subject) -> Totals | None:
    """What LiteLLM has. It knows nothing of defaults and of the values of a group."""
    return await totals_of(litellm_db, subject) if in_litellm(subject) else Totals(subject.team_id)


async def _table(
    db: AsyncSession, litellm_db: AsyncSession, litellm: LiteLLMClient, subject: Subject, now: Totals, at: datetime
) -> dict:
    for_many = not in_litellm(subject)
    served = await models_served(litellm)
    groups = await granted_to(litellm_db, [subject.user_id]) if subject.scope == "user" and subject.user_id else {}
    budgets = (await rules_of(db, Budget, [subject], groups=groups))[subject]
    rates = (await rules_of(db, RateLimit, [subject], groups=groups))[subject]
    boost = await active_boost(db, subject.team_id, subject.user_id) if now.common else None
    raises = await raises_of(db, at, [subject.user_id]) if subject.scope == "user" and subject.user_id else {}
    nothing = Found()
    total = budgets.get(ALL_MODELS, nothing)
    without, of_owner = outside_total(budgets), frozenset()
    if subject.scope == "key" and now.owner and not now.team_id:
        of_owner = outside_total(await budgets_of_person(db, litellm_db, now.owner))
        applied = total.applied or rates.get(ALL_MODELS, nothing).applied
        if applied and not applied.key_hash:  # A total that was set for one key is about everything the key does.
            without = of_owner
    if for_many:
        total = _budget_of(total, at) | {"litellm": None}
    else:
        total = total_budget(subject, now, total, boost, at)
        total["litellm"]["restarts"] = _restarts(subject, now, at)

    month = window(MONTH, None, at)
    counted = not for_many and (subject.scope != "team_user" or subject.user_id)
    asked = {month, total["window"], *(window_of(rules.own or rules.other, at) for rules in budgets.values())}
    spent = await spent_in(db, [(subject, of_time) for of_time in asked]) if counted else {}

    def spent_on(model: str, of_time: Window) -> float | None:
        by_model = spent.get((subject, of_time), {})
        nanos = in_total(by_model, without) if model == ALL_MODELS else by_model.get(model, 0)
        return dollars(nanos) if counted else None

    def raised(model: str, of_model: dict) -> dict | None:
        rules, more = budgets.get(model, nothing), raises.get((subject.user_id, model))
        applied = rules.own or rules.other
        if not (more and applied and more.lifts(applied.nanos, of_model["window"])):
            return None
        return {"budget": dollars(more.nanos), "until": of_model["window"].shown()["end"]}

    usable = await _usable(litellm_db, subject, now, served)
    still = {model for found in (budgets, rates) for model, rules in found.items() if rules.own}
    still |= {*spent.get((subject, month), {}), *now.model_tpm, *now.model_rpm}
    priced = {d["model_name"] for d in served.deployments if has_price(d)}
    rows = [
        {
            "model": ALL_MODELS,
            "usable": True,
            "priced": True,
            "spent": spent_on(ALL_MODELS, total["window"]),
            "without": [],
            **total_rate(now, rates.get(ALL_MODELS, nothing)),
            **total,
            "raise": raised(ALL_MODELS, total),
        }
    ]
    for model in [*sorted(usable), *sorted(still - usable - {ALL_MODELS})]:
        old = {"tpm": now.model_tpm.get(model), "rpm": now.model_rpm.get(model)}
        of_model = _budget_of(budgets.get(model, nothing), at)
        rows.append(
            {
                "model": model,
                "usable": model in usable,
                "priced": model in priced or model not in served.names.models,
                "spent": spent_on(model, of_model["window"]),
                **_rate_of(rates.get(model, nothing)),
                **of_model,
                "raise": raised(model, of_model),
                "litellm": old if any(v is not None for v in old.values()) else None,
            }
        )
    per_key = None
    if subject.scope in ("user", GROUP) and not await is_only_gateway(db):
        per_key = dict(zip(("tpm", "rpm"), await default_rate_limits(db, None), strict=True))
    listed = {row["model"] for row in rows}
    rows[0]["without"] = sorted(without & listed)  # what the default says of a model nobody here can call is no news
    return {
        **subject._asdict(),
        "name": now.name,
        "boost": shown_boost(boost),
        "left_out": sorted(of_owner),  # by the total of the person whose key it is
        "per_key": per_key,  # what LiteLLM holds every personal key to besides, over all models
        "rows": rows,
    }


# ─── Saving ───────────────────────────────────────────────────


def _next_window(period: str, before: Window, at: datetime, held: Window | None = UNCHANGED) -> Window:
    """What a new amount counts over. Without another period that goes on, or the money spent would be forgotten.

    ``held`` is what LiteLLM counts over, for a budget it keeps too. It can only start a number of days today,
    unless it counts that many already: then its date is moved to the one here.
    """
    goes_on = before.period == period and (held is UNCHANGED or (held is not None and held.period == period))
    return before if goes_on else window(period, None, at)


def _stored(nanos: int | None, of_time: Window, outside: bool = False) -> dict:
    """The columns of a rule. "No limit" has no period."""
    period = MONTH if nanos is None else of_time.period
    since = of_time.start.date() if counts_days(period) else None
    return {"nanos": nanos, "period": period, "since": since, "outside_total": outside}


def _whole(change: Change, row: dict) -> Change:
    """What is saved with a budget that is, or was, outside the total: every value that is shown beside it.

    What came from a group or the default becomes the row's own, and nothing that changes there later can stop
    the model. Without the mark the values stay for the same reason: they are what the person looked at.
    """
    if change.reset or not (change.outside_total or row["outside_total"]):
        return change
    if not change.has_budget and change.outside_total is None:
        return change  # only TPM and RPM, which are not what takes it out
    shown = {} if change.has_rate else {"tpm": row["tpm"], "rpm": row["rpm"]}
    if not change.has_budget:
        shown["budget"] = None if row["budget"] is None else Decimal(str(row["budget"]))
    return change.model_copy(update=shown)


def _reason(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        return f"LiteLLM refused the change, so nothing was saved. {error.response.text[:300]}"
    return "Could not reach LiteLLM, so nothing was saved. Try again later."


async def save_rows(
    db: AsyncSession,
    litellm_db: AsyncSession,
    litellm: LiteLLMClient,
    subject: Subject,
    changes: Iterable[Change],
    by: str,
    email: str | None = None,
    *,
    keeps_raise: bool = False,
) -> None:
    """All rows are saved or none. The totals go to LiteLLM as well, before anything counts here.

    A new budget of a person ends what was more for a period only, unless that is to go on: ``keeps_raise``.
    """
    at, now = datetime.now(UTC), await _now(litellm_db, subject)
    if now is None:
        raise HTTPException(status_code=404, detail="Not found in LiteLLM")
    table = await _table(db, litellm_db, litellm, subject, now, at)
    rows = {row["model"]: row for row in table["rows"]}
    sent = list(changes)
    changes = {change.model: change for change in sent}
    if len(changes) < len(sent):
        raise HTTPException(status_code=422, detail="The same model is given twice")
    if unknown := changes.keys() - rows.keys():
        raise HTTPException(status_code=422, detail=f"Models that cannot be used here: {', '.join(sorted(unknown))}")
    total = changes.get(ALL_MODELS)
    if total and table["boost"] and (total.reset or total.has_budget):
        raise HTTPException(status_code=409, detail=_RAISED)
    await _keep_everybody_held(db, subject, total)

    for change in sent:
        if change.outside_total is not None and (change.model == ALL_MODELS or subject.scope not in ("user", GROUP)):
            detail = _TOTAL_OUTSIDE if change.model == ALL_MODELS else _NOT_OUTSIDE
            raise HTTPException(status_code=422, detail=detail)

    stamp = {"updated_by": by}
    is_each_member = subject == Subject("team_user", subject.team_id) and in_litellm(subject)
    budgets_beside, rates_beside = await _in_other_groups(db, subject)
    windows: dict[str, Window] = {}
    for model, asked in changes.items():
        row = rows[model]
        change = _whole(asked, row)
        outside = row["outside_total"] if change.outside_total is None else change.outside_total
        held = now.window(at) if model == ALL_MODELS and keeps_budget(subject) else UNCHANGED
        windows[model] = _next_window(change.period or row["period"] or MONTH, row["window"], at, held)
        # "No limit" is only worth a rule where something else would apply without it.
        budget_behind = row["other_budget"] is not None or row["other_outside_total"] or model in budgets_beside
        rate_behind = (row["other_tpm"], row["other_rpm"]) != (None, None) or model in rates_beside
        if outside and (change.has_budget or row["own_budget"]):
            # Outside the total nothing else holds, so a value that comes later must not either.
            budget_behind = rate_behind = True
        if change.reset or (change.has_budget and change.budget is None and not budget_behind):
            await _drop(db, Budget, subject, model)
        elif change.has_budget:
            nanos = None if change.budget is None else int(change.budget * DOLLAR)
            if model == ALL_MODELS and is_each_member:
                await _keep_members_budgets(db, litellm_db, subject, by, at)
            await _put(db, Budget, subject, model, _stored(nanos, windows[model], outside) | stamp)
        if change.reset or (change.has_rate and (change.tpm, change.rpm) == (None, None) and not rate_behind):
            await _drop(db, RateLimit, subject, model)
        elif change.has_rate:
            if model == ALL_MODELS and is_each_member:
                await _keep_members_rates(db, litellm_db, subject, by)
            await _put(db, RateLimit, subject, model, {"tpm": change.tpm, "rpm": change.rpm} | stamp)
    if subject.scope == "user" and subject.user_id and not keeps_raise:
        await drop_raises(db, subject.user_id, [c.model for c in changes.values() if c.reset or c.has_budget])
    if total and in_litellm(subject):
        given = _for_litellm(subject, total, rows[ALL_MODELS])
        if subject.scope == "user" and await is_only_gateway(db):
            # What LiteLLM still has would hold the person beside the new one.
            unchanged = now.rate == (None, None) or not (total.reset or total.has_rate)
            given = {"rate": UNCHANGED if unchanged else (None, None)}
        try:
            await write_totals(
                litellm,
                litellm_db,
                subject,
                now,
                email=email,
                window=windows[ALL_MODELS],
                raised=await _only_raised(db, subject) if is_each_member else (),
                own_rates=await _with_own_rates(db, subject) if is_each_member else (),
                **given,
            )
        except httpx.HTTPError as error:
            logger.warning("LiteLLM did not take the total of %s", subject, exc_info=True)
            await db.rollback()
            raise HTTPException(status_code=502, detail=_reason(error)) from error
    await db.commit()


async def budgets_of_person(db: AsyncSession, litellm_db: AsyncSession, user_id: str) -> dict[str, Found]:
    person, groups = Subject("user", user_id=user_id), await granted_to(litellm_db, [user_id])
    return (await rules_of(db, Budget, [person], groups=groups))[person]


async def applied_budget(db: AsyncSession, litellm_db: AsyncSession, user_id: str) -> Budget | None:
    """The rule over all models that counts for a person, without what is raised for a period."""
    found = (await budgets_of_person(db, litellm_db, user_id)).get(ALL_MODELS, Found())
    return found.own or found.other


async def raise_budgets(
    db: AsyncSession, litellm_db: AsyncSession, user_id: str, amounts: Mapping[str, Decimal], by: str
) -> None:
    """More for one person on each of these models, until the period of the budget ends. The caller commits."""
    at, budgets, raises = datetime.now(UTC), await budgets_of_person(db, litellm_db, user_id), {}
    for model, amount in amounts.items():
        found = budgets.get(model, Found())
        applied, name = found.own or found.other, "all models" if model == ALL_MODELS else model
        if applied is None or applied.nanos is None:
            raise HTTPException(status_code=409, detail=f"There is no budget to raise for {name}")
        raises[model] = Raise(int(amount * DOLLAR), applied.period, window_of(applied, at).end)
        if raises[model].nanos <= applied.nanos:
            detail = f"The budget for {name} is ${dollars(applied.nanos):,.2f} already. A raise must be more."
            raise HTTPException(status_code=422, detail=detail)
    for model, new in raises.items():
        await put_raise(db, user_id, model, new, by)


async def _in_other_groups(db: AsyncSession, subject: Subject) -> tuple[set[str], set[str]]:
    """The models for which other access groups have a budget, and those for which they have TPM or RPM.

    Someone may be in several groups, so a group without a limit must say so where another has one.
    """
    if subject.scope != GROUP:
        return set(), set()
    others = Budget.scope == GROUP, Budget.team_id != subject.team_id, Budget.nanos.is_not(None)
    budgets = await db.scalars(select(Budget.model).where(*others))
    has_rate = or_(RateLimit.tpm.is_not(None), RateLimit.rpm.is_not(None))
    others = RateLimit.scope == GROUP, RateLimit.team_id != subject.team_id, has_rate
    return set(budgets), set(await db.scalars(select(RateLimit.model).where(*others)))


async def _only_raised(db: AsyncSession, each: Subject) -> list[str]:
    """The members of a team whose budget is raised and who have none of their own."""
    own = select(Budget.user_id).filter_by(scope="team_user", team_id=each.team_id, model=ALL_MODELS)
    of_team = CustomMemberBudgetBoost.team_id == each.team_id, CustomMemberBudgetBoost.status == "active"
    raised = select(CustomMemberBudgetBoost.user_id).where(*of_team, CustomMemberBudgetBoost.user_id.not_in(own))
    return list(await db.scalars(raised))


async def _with_own_rates(db: AsyncSession, each: Subject) -> list[str]:
    """The members of a team with TPM and RPM over all models of their own."""
    own = select(RateLimit.user_id).filter_by(scope="team_user", team_id=each.team_id, model=ALL_MODELS)
    return list(await db.scalars(own.where(RateLimit.user_id != "")))


async def _held_by_litellm(
    db: AsyncSession, litellm_db: AsyncSession, table: type[Budget] | type[RateLimit], each: Subject
) -> dict[Subject, Totals]:
    """The members with values of their own in LiteLLM, when the first new value for each member comes.

    Until then theirs was the one that applied. The new one would count for them too, unasked.
    """
    if (await rules_of(db, table, [each], ALL_MODELS))[each].get(ALL_MODELS):
        return {}
    own = sorted(await members_with_own_values(litellm_db, each.team_id))
    totals = await members_totals(litellm_db, each.team_id, own)
    members = {Subject("team_user", each.team_id, user_id): now for user_id, now in totals.items()}
    rules = await rules_of(db, table, members, ALL_MODELS)
    return {member: now for member, now in members.items() if rules[member].get(ALL_MODELS, Found()) == Found()}


async def _keep_members_budgets(
    db: AsyncSession, litellm_db: AsyncSession, each: Subject, by: str, at: datetime
) -> None:
    raised = select(CustomMemberBudgetBoost).where(
        CustomMemberBudgetBoost.team_id == each.team_id, CustomMemberBudgetBoost.status == "active"
    )
    boosts = {boost.user_id: boost for boost in await db.scalars(raised)}
    for member, now in (await _held_by_litellm(db, litellm_db, Budget, each)).items():
        boost = boosts.get(member.user_id)
        if boost and now.common and boost.original_max_budget == now.common.budget:
            continue  # Someone who is only raised for a time follows the team's again after that.
        held = total_budget(member, now, Found(), boost, at)
        if held["own_budget"]:
            nanos = None if held["budget"] is None else round(held["budget"] * DOLLAR)
            await _put(db, Budget, member, ALL_MODELS, _stored(nanos, held["window"]) | {"updated_by": by})


async def _keep_members_rates(db: AsyncSession, litellm_db: AsyncSession, each: Subject, by: str) -> None:
    for member, now in (await _held_by_litellm(db, litellm_db, RateLimit, each)).items():
        if now.own_rate:
            tpm, rpm = now.rate
            await _put(db, RateLimit, member, ALL_MODELS, {"tpm": tpm, "rpm": rpm, "updated_by": by})


_BOTH_NEEDED = (
    "Only the gateway counts TPM and RPM of personal keys, so everybody needs both. "
    "Let LiteLLM count them again before you take one away."
)


async def _keep_everybody_held(db: AsyncSession, subject: Subject, total: Change | None) -> None:
    """Without TPM and RPM in LiteLLM the default is what holds those who have no others."""
    takes_away = total and (total.reset or (total.has_rate and None in (total.tpm, total.rpm)))
    if takes_away and subject == Subject("user") and await hold_only_gateway(db):
        raise HTTPException(status_code=409, detail=_BOTH_NEEDED)


def _for_litellm(subject: Subject, total: Change, row: dict) -> dict:
    if total.reset:
        return {"reset": True}
    budget: Any = UNCHANGED
    if total.has_budget and keeps_budget(subject):
        budget = None if total.budget is None else float(total.budget)
        if budget is None and subject.scope == "team_user" and subject.user_id and row["other_budget"] is not None:
            budget = NO_BUDGET
    return {"budget": budget, "rate": (total.tpm, total.rpm) if total.has_rate else UNCHANGED}


async def change_member_budget(
    db: AsyncSession,
    litellm: LiteLLMClient,
    litellm_db: AsyncSession,
    team_id: str,
    user_id: str,
    budget: float,
    by: str,
    **rate: int | None,
) -> None:
    """Set one member's budget in LiteLLM, and the new one with it where one applies. The caller commits.

    A rate that is None stays.
    """
    member, at = Subject("team_user", team_id, user_id), datetime.now(UTC)
    now = await totals_of(litellm_db, member)
    if now is None:
        raise HTTPException(status_code=404, detail="This user is not a member of the team")
    given = {name: value for name, value in rate.items() if value is not None}
    await follow_rate(db, member, by, given)
    of_time = await follow_litellm(db, member, by, budget=budget, held=now.window(at), at=at)
    if of_time is None:
        await give_member(litellm, litellm_db, member, now, budget, **rate)
        return
    if await active_boost(db, team_id, user_id):
        raise HTTPException(status_code=409, detail=_RAISED)
    if period := new_period(now, of_time, at):
        given["budget_duration"] = period
    await litellm.patch_team_member(team_id, user_id, max_budget_in_team=budget, **given)
    if period:
        await start_with(litellm_db, member, now, of_time, at)


async def follow_litellm(
    db: AsyncSession,
    subject: Subject,
    by: str,
    *,
    budget: float | None = UNCHANGED,
    period: str | None = None,
    held: Window | None = UNCHANGED,
    at: datetime | None = None,
) -> Window | None:
    """Another screen changed this budget in LiteLLM. Change the new one too, if one applies to the subject.

    Returns what the new one counts over, None without one. ``held`` is what LiteLLM counted over until now. The
    caller commits. Where no new budget applies nothing changes, so that nobody gets one unasked.
    """
    found = (await rules_of(db, Budget, [subject], ALL_MODELS))[subject].get(ALL_MODELS, Found())
    applied, at = found.own or found.other, at or datetime.now(UTC)
    if found.own is None and (budget is UNCHANGED or period_of(found.other) is None):
        return None
    if budget is UNCHANGED:
        nanos = applied.nanos
    else:
        budget = limit_or_none(budget, NO_BUDGET)
        nanos = None if budget is None else round(budget * DOLLAR)
        if nanos is None and period_of(found.other) is None:
            await _drop(db, Budget, subject, ALL_MODELS)
            return None
    of_time = _next_window(period or period_of(applied) or MONTH, window_of(applied, at), at, held)
    await _put(db, Budget, subject, ALL_MODELS, _stored(nanos, of_time) | {"updated_by": by})
    return None if nanos is None else of_time


class KeyRates(NamedTuple):
    """TPM and RPM over all models that the gateway has for a key. The default counts where the key has no own."""

    own: tuple[int | None, int | None] = (None, None)
    default: tuple[int | None, int | None] = (None, None)


async def rates_of_keys(db: AsyncSession, keys: list[str]) -> dict[str, KeyRates]:
    """What holds each key beside what LiteLLM has for it."""
    of_keys = RateLimit.scope == "key", RateLimit.model == ALL_MODELS, RateLimit.key_hash.in_(["", *keys])
    rules = {rule.key_hash: (rule.tpm, rule.rpm) for rule in await db.scalars(select(RateLimit).where(*of_keys))}
    default = KeyRates(default=rules[""]) if "" in rules else KeyRates()
    return {key: KeyRates(own=rules[key]) if key in rules else default for key in keys}


async def follow_rate(
    db: AsyncSession,
    subject: Subject,
    by: str,
    changed: Mapping[str, Any],
    groups: Iterable[str] = (),
    *,
    only_own: bool = False,
) -> None:
    """The same for TPM and RPM over all models. ``changed`` is what LiteLLM was given, whatever else is in it.

    What was not changed there stays as it applied here, and who is given just what already applies gets no value of
    their own. ``groups`` are those of a person. ``only_own`` is for a screen that says the default goes on: it
    changes the value the subject has of its own, and never makes one.

    Where nothing applies here LiteLLM is left to hold it. That of a person it does not get when only the gateway
    counts, so then it is always put down here.
    """
    names = ("tpm_limit", "rpm_limit")
    if not any(name in changed for name in names):
        return
    found = (await rules_of(db, RateLimit, [subject], ALL_MODELS, {subject.user_id: groups}))[subject]
    own, other = found.get(ALL_MODELS, Found())
    nothing = None, None
    behind = (other.tpm, other.rpm) if other else nothing
    if own is None and (only_own or behind == nothing and not (subject.scope == "user" and await is_only_gateway(db))):
        return
    applied = (own.tpm, own.rpm) if own else behind
    pairs = zip(names, applied, strict=True)
    rate = tuple(limit_or_none(changed[name], NO_RATE) if name in changed else value for name, value in pairs)
    if own is None and rate == behind:
        return
    if rate == behind == nothing:
        await _drop(db, RateLimit, subject, ALL_MODELS)
    else:
        await _put(db, RateLimit, subject, ALL_MODELS, {"tpm": rate[0], "rpm": rate[1], "updated_by": by})

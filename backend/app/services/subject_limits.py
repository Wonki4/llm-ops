"""The budgets and limits of one subject, as one table with a row per model.

A subject is a person's personal keys, a team, each of its members, one member, a key, or the
default of one of these. Money is in dollars here, and in nano-dollars in the rules.
"""

import logging
import uuid
from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, NamedTuple, TypeVar

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, func, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.litellm import LiteLLMClient
from app.db.models.custom_member_budget_boost import CustomMemberBudgetBoost
from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_model_rate_limit import CustomModelRateLimit as RateLimit
from app.services.budget_periods import MONTH, window
from app.services.litellm_totals import (
    NO_BUDGET,
    NO_RATE,
    UNCHANGED,
    Totals,
    keeps_budget,
    limit_or_none,
    members_totals,
    members_with_own_values,
    totals_of,
    write_totals,
)
from app.services.member_budget_boost import active_boost
from app.services.model_budgets import ALL_MODELS, DOLLAR, Subject, dollars, spend_of
from app.services.model_prices import has_price
from app.services.model_rate_limits import Served, served_models
from app.services.personal_access import ALL_PROXY_MODELS, access_groups_from_model_info, expand_grant

logger = logging.getLogger(__name__)

_ALL_TEAM_MODELS = "all-team-models"
_RAISED = "임시 증액 중에는 합계 예산을 고칠 수 없습니다. 증액을 먼저 취소하세요."


class Change(BaseModel):
    """What one row becomes. A value that is not sent stays, null is no limit."""

    model: str = Field(min_length=1, max_length=256)
    budget: Decimal | None = Field(None, ge=0, lt=NO_BUDGET, decimal_places=2)
    tpm: int | None = Field(None, ge=1, lt=NO_RATE)
    rpm: int | None = Field(None, ge=1, lt=NO_RATE)
    reset: bool = False  # remove the subject's own values

    @model_validator(mode="after")
    def _says_something(self) -> "Change":
        if ("tpm" in self.model_fields_set) != ("rpm" in self.model_fields_set):
            raise ValueError("tpm and rpm are one limit, send both")
        if self.reset == (self.has_budget or self.has_rate):
            raise ValueError("send either values or reset")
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


def _line(subject: Subject) -> list[Subject]:
    """The subject and those whose rules apply to it without its own, the closest first."""
    line = [subject]
    if subject.scope == "team_user" and subject.user_id:
        line.append(Subject("team_user", subject.team_id))
    if any(subject[1:]):
        line.append(Subject(subject.scope))
    return line


async def rules_of(
    db: AsyncSession, table: type[R], subjects: Iterable[Subject], model: str | None = None
) -> dict[Subject, dict[str, Found]]:
    """For each subject and model its own rule, and the one that applies without it."""
    lines = {subject: _line(subject) for subject in subjects}
    names = tuple_(table.scope, table.team_id, table.user_id, table.key_hash)
    where = [names.in_({tuple(s) for line in lines.values() for s in line})]
    if model is not None:
        where.append(table.model == model)
    by_model: dict[str, dict[Subject, R]] = defaultdict(dict)
    for rule in await db.scalars(select(table).where(*where).execution_options(populate_existing=True)):
        by_model[rule.model][Subject(rule.scope, rule.team_id, rule.user_id, rule.key_hash)] = rule
    return {
        subject: {
            name: Found(rules.get(subject), next((rules[s] for s in line[1:] if s in rules), None))
            for name, rules in by_model.items()
        }
        for subject, line in lines.items()
    }


async def _put(db: AsyncSession, table: type[R], subject: Subject, model: str, values: dict) -> None:
    await db.execute(
        insert(table)
        .values(id=uuid.uuid4(), model=model, **subject._asdict(), **values)
        .on_conflict_do_update(constraint=f"uq_{table.__tablename__}_subject", set_=values | {"updated_at": func.now()})
    )


async def _drop(db: AsyncSession, table: type[R], subject: Subject, model: str) -> None:
    await db.execute(delete(table).filter_by(model=model, **subject._asdict()))


# ─── The models of a subject ──────────────────────────────────


async def _served(litellm: LiteLLMClient) -> Served:
    if (served := await served_models(litellm)) is None:
        detail = "LiteLLM에서 모델 목록을 읽지 못했습니다. 잠시 뒤에 다시 시도하세요."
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


def _budget_of(found: Found) -> dict:
    applied = found.own or found.other
    return {
        "budget": applied and dollars(applied.nanos),
        "own_budget": found.own is not None,
        "other_budget": found.other and dollars(found.other.nanos),
    }


def _rate_of(found: Found) -> dict:
    applied = found.own or found.other
    return {
        "tpm": applied and applied.tpm,
        "rpm": applied and applied.rpm,
        "own_rate": found.own is not None,
        "other_tpm": found.other and found.other.tpm,
        "other_rpm": found.other and found.other.rpm,
    }


def total_rate(now: Totals) -> dict:
    """TPM and RPM over all models are only LiteLLM's."""
    behind = now.common or Totals("")
    applied = now if now.own or not now.common else now.common
    values = (now.tpm, now.rpm, behind.tpm, behind.rpm)
    return {
        "tpm": applied.tpm,
        "rpm": applied.rpm,
        "own_rate": applied is now and any(v is not None for v in values),
        "other_tpm": behind.tpm,
        "other_rpm": behind.rpm,
    }


def total_budget(subject: Subject, now: Totals, found: Found, boost: CustomMemberBudgetBoost | None) -> dict:
    """The new budget, or LiteLLM's as long as no new one applies, with what LiteLLM holds beside it."""
    row = _budget_of(found)
    held = now.applied_budget
    if keeps_budget(subject):
        if found.other is None and now.common:
            row["other_budget"] = now.common.budget
        if found == Found():
            row["budget"] = boost.original_max_budget if boost else held
            row["own_budget"] = now.budget is not None or now.unlimited
    expected = {row["budget"], boost.boost_max_budget if boost else None}
    if held is None:
        state = "none"
    elif found == Found() and keeps_budget(subject):
        state = "only"
    elif keeps_budget(subject) and held in expected and (now.spent or 0) < held:
        state = "same"
    else:
        state = "differs"
    # Whether giving up the subject's own values changes anything there.
    own = keeps_budget(subject) and (now.budget is not None or now.unlimited)
    return row | {"litellm": {"budget": held, "spent": now.spent, "state": state, "own": own}}


def shown_boost(boost: CustomMemberBudgetBoost | None) -> dict | None:
    return boost and {"budget": boost.boost_max_budget, "expires_at": boost.expires_at.isoformat()}


async def read_table(
    db: AsyncSession, litellm_db: AsyncSession, litellm: LiteLLMClient, subject: Subject, *, editable: bool
) -> dict | None:
    """None when LiteLLM does not know the subject."""
    is_default = not any(subject[1:])
    now = Totals("") if is_default else await totals_of(litellm_db, subject)
    if now is None:
        return None
    served = await _served(litellm)
    budgets = (await rules_of(db, Budget, [subject]))[subject]
    rates = (await rules_of(db, RateLimit, [subject]))[subject]
    month = window(MONTH, None, datetime.now(UTC))
    counted = subject.scope != "team_user" or subject.user_id
    spent = (await spend_of(db, month, [subject]))[subject] if counted and not is_default else None
    boost = await active_boost(db, subject.team_id, subject.user_id) if now.common else None

    usable = await _usable(litellm_db, subject, now, served)
    still = {model for found in (budgets, rates) for model, rules in found.items() if rules.own}
    still |= {*(spent or {}), *now.model_tpm, *now.model_rpm}
    priced = {d["model_name"] for d in served.deployments if has_price(d)}
    nothing = Found()
    rows = [
        {
            "model": ALL_MODELS,
            "usable": True,
            "priced": True,
            "spent": None if spent is None else dollars(sum(spent.values())),
            **total_rate(now),
            **(
                _budget_of(budgets.get(ALL_MODELS, nothing)) | {"litellm": None}
                if is_default
                else total_budget(subject, now, budgets.get(ALL_MODELS, nothing), boost)
            ),
        }
    ]
    for model in [*sorted(usable), *sorted(still - usable - {ALL_MODELS})]:
        old = {"tpm": now.model_tpm.get(model), "rpm": now.model_rpm.get(model)}
        rows.append(
            {
                "model": model,
                "usable": model in usable,
                "priced": model in priced or model not in served.names.models,
                "spent": None if spent is None else dollars(spent.get(model, 0)),
                **_rate_of(rates.get(model, nothing)),
                **_budget_of(budgets.get(model, nothing)),
                "litellm": old if any(v is not None for v in old.values()) else None,
            }
        )
    return {
        **subject._asdict(),
        "name": now.name,
        "month": month.month,
        "starts_again": month.shown()["end"],
        "editable": editable,
        "total_rate": not is_default,
        "boost": shown_boost(boost),
        "rows": rows,
    }


# ─── Saving ───────────────────────────────────────────────────


def _reason(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        return f"LiteLLM이 저장을 거절해 아무것도 바꾸지 않았습니다. {error.response.text[:300]}"
    return "LiteLLM에 연결하지 못해 아무것도 바꾸지 않았습니다. 잠시 뒤에 다시 시도하세요."


async def save_rows(
    db: AsyncSession,
    litellm_db: AsyncSession,
    litellm: LiteLLMClient,
    subject: Subject,
    changes: Iterable[Change],
    by: str,
    email: str | None = None,
) -> None:
    """All rows are saved or none. The total goes to LiteLLM as well, before anything counts here."""
    table = await read_table(db, litellm_db, litellm, subject, editable=True)
    if table is None:
        raise HTTPException(status_code=404, detail="LiteLLM에 없는 대상입니다.")
    rows = {row["model"]: row for row in table["rows"]}
    sent = list(changes)
    changes = {change.model: change for change in sent}
    if len(changes) < len(sent):
        raise HTTPException(status_code=422, detail="같은 모델이 두 번 들어 있습니다.")
    if unknown := changes.keys() - rows.keys():
        raise HTTPException(status_code=422, detail=f"이 대상이 쓸 수 없는 모델입니다: {', '.join(sorted(unknown))}")
    total = changes.get(ALL_MODELS)
    if total and total.has_rate and not table["total_rate"]:
        raise HTTPException(status_code=422, detail="기본값에는 모든 모델 합계의 TPM, RPM을 정할 수 없습니다.")
    if total and table["boost"] and (total.reset or total.has_budget):
        raise HTTPException(status_code=409, detail=_RAISED)

    stamp = {"updated_by": by}
    for model, change in changes.items():
        row = rows[model]
        if change.reset or (change.has_budget and change.budget is None and row["other_budget"] is None):
            await _drop(db, Budget, subject, model)
        elif change.has_budget:
            nanos = None if change.budget is None else int(change.budget * DOLLAR)
            if model == ALL_MODELS and subject == Subject("team_user", subject.team_id):
                await _keep_members_budgets(db, litellm_db, subject, by)
            await _put(db, Budget, subject, model, {"nanos": nanos} | stamp)
        if model == ALL_MODELS:
            continue
        rate = {"tpm": change.tpm, "rpm": change.rpm}
        behind = row["other_tpm"], row["other_rpm"]
        if change.reset or (change.has_rate and not any((*rate.values(), *behind))):
            await _drop(db, RateLimit, subject, model)
        elif change.has_rate:
            await _put(db, RateLimit, subject, model, rate | stamp)
    if total:
        try:
            await write_totals(
                litellm,
                litellm_db,
                subject,
                await totals_of(litellm_db, subject) if any(subject[1:]) else Totals(""),
                email=email,
                **_for_litellm(subject, total, rows[ALL_MODELS]),
            )
        except httpx.HTTPError as error:
            logger.warning("LiteLLM did not take the total of %s", subject, exc_info=True)
            await db.rollback()
            raise HTTPException(status_code=502, detail=_reason(error)) from error
    await db.commit()


async def _keep_members_budgets(db: AsyncSession, litellm_db: AsyncSession, each: Subject, by: str) -> None:
    """Members with a budget of their own in LiteLLM keep it when the first new budget for each member comes.

    Until then theirs was the one that applied. The new one would count for them too, unasked.
    """
    if (await rules_of(db, Budget, [each], ALL_MODELS))[each].get(ALL_MODELS):
        return
    totals = await members_totals(
        litellm_db, each.team_id, sorted(await members_with_own_values(litellm_db, each.team_id))
    )
    members = {Subject("team_user", each.team_id, user_id): now for user_id, now in totals.items()}
    raised = select(CustomMemberBudgetBoost).where(
        CustomMemberBudgetBoost.team_id == each.team_id, CustomMemberBudgetBoost.status == "active"
    )
    boosts = {boost.user_id: boost for boost in await db.scalars(raised)}
    rules = await rules_of(db, Budget, members, ALL_MODELS)
    for member, now in members.items():
        boost = boosts.get(member.user_id)
        # Someone who is only raised for a time follows the team's again after that.
        only_raised = boost and now.common and boost.original_max_budget == now.common.budget
        if only_raised or rules[member].get(ALL_MODELS, Found()) != Found():
            continue
        held = total_budget(member, now, Found(), boost)
        if held["own_budget"]:
            nanos = None if held["budget"] is None else round(held["budget"] * DOLLAR)
            await _put(db, Budget, member, ALL_MODELS, {"nanos": nanos, "updated_by": by})


def _for_litellm(subject: Subject, total: Change, row: dict) -> dict:
    if total.reset:
        # A person's and a default's budget are only kept here, and a default has no rate either.
        return {"reset": True} if any(subject[1:]) else {}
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
    """Set one member's budget in LiteLLM, and the new one with it where one applies. The caller commits."""
    member = Subject("team_user", team_id, user_id)
    if await totals_of(litellm_db, member) is None:
        raise HTTPException(status_code=404, detail="이 팀의 팀원이 아닙니다.")
    if not await follow_litellm(db, member, budget, by):
        await litellm.update_team_member(team_id, user_id, max_budget_in_team=budget, **rate)
        return
    if await active_boost(db, team_id, user_id):
        raise HTTPException(status_code=409, detail=_RAISED)
    given = {name: value for name, value in rate.items() if value is not None}
    await litellm.patch_team_member(team_id, user_id, max_budget_in_team=budget, budget_duration=MONTH, **given)


async def follow_litellm(db: AsyncSession, subject: Subject, budget: float | None, by: str) -> bool:
    """Another screen changed this budget in LiteLLM. Change the new one too, if one applies to the subject.

    The caller commits. Where no new budget applies nothing changes, so that nobody gets one unasked.
    """
    found = (await rules_of(db, Budget, [subject], ALL_MODELS))[subject].get(ALL_MODELS, Found())
    if found.own is None and (found.other is None or found.other.nanos is None):
        return False
    budget = limit_or_none(budget, NO_BUDGET)
    if budget is None and (found.other is None or found.other.nanos is None):
        await _drop(db, Budget, subject, ALL_MODELS)
    else:
        nanos = None if budget is None else round(budget * DOLLAR)
        await _put(db, Budget, subject, ALL_MODELS, {"nanos": nanos, "updated_by": by})
    return True

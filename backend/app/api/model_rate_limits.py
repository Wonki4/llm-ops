"""Per-model rate limits the inference gateway enforces, as a user and the gateway read them.

They are set through ``subject_limits``. The gateway reads all rules and the owners of keys
through ``/api/external``, with ``rules_for_gateway`` and ``key_owners``.
"""

import asyncio
import logging
from collections import defaultdict
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from typing import NamedTuple

from fastapi import APIRouter, Depends
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import get_current_user
from app.clients.litellm import LiteLLMClient
from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_model_rate_limit import CustomModelRateLimit as Rule
from app.db.models.custom_user import CustomUser
from app.db.session import get_db, get_litellm_db
from app.services.access_group_settings import GROUP, granted_to, kept_groups
from app.services.budget_periods import Window, cycle, window, windows
from app.services.group_values import by_size
from app.services.input_rules import rules_for_gateway as input_rules
from app.services.model_budgets import ALL_MODELS, Subject, raises
from app.services.model_prices import current_prices
from app.services.model_rate_limits import (
    Caller,
    pick,
    served_models,
    source_of,
    team_names,
)
from app.services.personal_raises import raises_of
from app.services.subject_limits import groups_outside, outside_total, rules_of

logger = logging.getLogger(__name__)
router = APIRouter(tags=["model-rate-limits"])

_AWAY = timedelta(days=2)

# ─── What applies to one user ─────────────────────────────────


def _applied(
    scope: str, rule: Rule, *, team_id="", user_id="", key_hash="", key_alias=None, team_alias=None, without=()
) -> dict:
    return {
        "rule_id": str(rule.id),
        "model": rule.model,
        "scope": scope,  # what is counted: a group's rule counts for the person
        "team_id": team_id,
        "team_alias": team_alias,
        "user_id": user_id,
        "key_hash": key_hash,
        "key_alias": key_alias,
        "rpm": rule.rpm,
        "tpm": rule.tpm,
        "source": source_of(rule),
        "without": sorted(without) if rule.model == ALL_MODELS else [],
    }


async def _by_model(db: AsyncSession, *where) -> dict[str, list[Rule]]:
    found = defaultdict(list)
    for rule in await db.scalars(select(Rule).where(*where).order_by(Rule.model)):
        found[rule.model].append(rule)
    return found


async def applied_to_user(db: AsyncSession, litellm_db: AsyncSession, user_id: str) -> list[dict]:
    """One row per limit: the user, each of their teams, and their keys where a key has its own rule."""
    keys = (
        await litellm_db.execute(
            text('SELECT token, key_alias, team_id FROM "LiteLLM_VerificationToken" WHERE user_id = :user_id'),
            {"user_id": user_id},
        )
    ).all()
    memberships = await litellm_db.execute(
        text('SELECT team_id FROM "LiteLLM_TeamMembership" WHERE user_id = :user_id'), {"user_id": user_id}
    )
    teams = sorted({r.team_id for r in memberships} | {k.team_id for k in keys if k.team_id})
    names = await team_names(litellm_db, set(teams))
    aliases = {k.token: k.key_alias for k in keys}
    groups = tuple((await granted_to(litellm_db, [user_id])).get(user_id, ()))
    rules = await _by_model(
        db,
        Rule.team_id.in_(["", *teams, *groups]),
        Rule.user_id.in_(["", user_id]),
        Rule.key_hash.in_(["", *aliases]),
    )
    person, groups_first = Subject("user", user_id=user_id), await groups_outside(db)
    without = outside_total((await rules_of(db, Budget, [person], groups={user_id: groups}))[person])
    rows = []
    for model, of_model in rules.items():
        caller = Caller(user_id=user_id, team_id="", key_hash="", groups=groups)
        alone = pick(of_model, caller, groups_first.get(model, ()))
        if "user" in alone:
            rows.append(_applied("user", alone["user"], user_id=user_id, without=without))
        for team in teams:
            picked = pick(of_model, Caller(user_id=user_id, team_id=team, key_hash=""))
            for scope in ("team_user", "team"):
                if scope in picked:
                    whose = {"team_id": team, "team_alias": names.get(team)}
                    if scope == "team_user":
                        whose["user_id"] = user_id
                    rows.append(_applied(scope, picked[scope], **whose))
        for rule in of_model:
            if rule.scope == "key":
                rows.append(_applied("key", rule, key_hash=rule.key_hash, key_alias=aliases.get(rule.key_hash)))
    return rows


@router.get("/api/me/model-rate-limits")
async def list_mine(
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    return {"limits": await applied_to_user(db, litellm_db, user.litellm_user_id or user.user_id)}


# ─── The gateway ──────────────────────────────────────────────


class _Amount(NamedTuple):
    nanos: int | None
    period: str
    since: date | None
    outside_total: bool


_Budgets = dict[tuple[str, Subject], _Amount]


async def _budgets_now(db: AsyncSession, litellm_db: AsyncSession, now: datetime) -> _Budgets:
    """Every budget, with the raises that last at this moment. A raise has the period of what it raises."""
    subject, amount = (Budget.scope, Budget.team_id, Budget.user_id, Budget.key_hash), _Amount._fields
    rows = await db.execute(select(Budget.model, *subject, *(getattr(Budget, name) for name in amount)))
    budgets = {(row.model, Subject(*row[1:5])): _Amount(*row[5:]) for row in rows}
    for member, nanos in (await raises(db)).items():
        line = (member, member._replace(user_id=""), Subject("team_user"))
        applied = next((budgets[ALL_MODELS, s] for s in line if (ALL_MODELS, s) in budgets), None)
        if applied and applied.nanos is not None and applied.nanos < nanos:
            budgets[ALL_MODELS, member] = applied._replace(nanos=nanos)
    return budgets | await _raised_people(db, litellm_db, budgets, now)


async def _raised_people(db: AsyncSession, litellm_db: AsyncSession, budgets: _Budgets, now: datetime) -> _Budgets:
    """What people have more of until their period ends, as values of their own.

    What applies to them without it may be a group's. LiteLLM's database is asked for their groups only where that
    can be, and the gateways get their rules without it too. Then a raise waits where a group has more a day.
    """
    raises, of_groups = await raises_of(db, now), defaultdict(dict)
    for (model, subject), amount in budgets.items():
        if subject.scope == GROUP:
            of_groups[model][subject.team_id] = amount
    people = {user_id: Subject("user", user_id=user_id) for user_id, _ in raises}
    asked = {user_id for user_id, model in raises if model in of_groups and (model, people[user_id]) not in budgets}
    granted = {}
    if asked:
        try:
            granted = await asyncio.wait_for(granted_to(litellm_db, asked), timeout=2)
        except Exception:
            logger.warning("Could not read from LiteLLM's database in which groups people are", exc_info=True)
            granted = None
    raised = {}
    for (user_id, model), more in raises.items():
        person, groups = people[user_id], of_groups.get(model, {})
        line = [budgets.get((model, person))]
        if user_id in asked:
            if granted is None and by_size({"": more, **groups})[0]:
                continue
            theirs = (granted or {}).get(user_id, ())
            line += [groups[name] for name in by_size(groups) if name in theirs]
        applied = next((amount for amount in (*line, budgets.get((model, Subject("user")))) if amount), None)
        if applied and more.lifts(applied.nanos, window(applied.period, applied.since, now)):
            raised[model, person] = applied._replace(nanos=more.nanos)
    return raised


def _for_two_days(period: str, since: date | None, now: datetime) -> list[Window]:
    """What a gateway needs to go on when this backend is away: the current window and the next ones."""
    count = 3
    while (found := windows(period, since, now, count))[-1].end < now + _AWAY:
        count *= 2
    return found


async def rules_for_gateway(db: AsyncSession, litellm_db: AsyncSession, litellm: LiteLLMClient) -> dict:
    """Every limit and budget, the order of the budgets of groups, which model answers what input, the names a call
    may use for a model, and what is needed to count money.

    Names and prices are None as long as LiteLLM never answered. The gateway then keeps those it has.
    """
    rules = (
        await db.execute(select(Rule.model, Rule.scope, Rule.team_id, Rule.user_id, Rule.key_hash, Rule.rpm, Rule.tpm))
    ).all()
    served = await served_models(litellm)
    now = datetime.now(UTC)
    prices = {
        deployment_id: current_prices(deployment, now)
        for deployment in (served.deployments if served else [])
        if (deployment_id := (deployment.get("model_info") or {}).get("id"))
    }
    budgets = await _budgets_now(db, litellm_db, now)
    of_groups = defaultdict(dict)
    for (model, subject), amount in budgets.items():
        if subject.scope == GROUP:
            of_groups[model][subject.team_id] = amount
    with_values = {rule.team_id for rule in rules if rule.scope == GROUP}.union(*of_groups.values())
    cycles = {cycle(b.period, b.since): (b.period, b.since) for b in budgets.values()}
    return {
        "rules": [dict(r._mapping) for r in rules],
        "budgets": [
            {"model": model, **subject._asdict(), "nanos": b.nanos, "cycle": cycle(b.period, b.since)}
            | {"outside_total": b.outside_total}
            for (model, subject), b in budgets.items()
        ],
        "budget_groups": {model: by_size(found) for model, found in of_groups.items()},  # the one that counts first
        # A gateway from before that takes the first group with a value, in this order.
        "groups": (await kept_groups(db)).in_order(with_values),
        "input_rules": await input_rules(db, served.deployments if served else None),
        "names": asdict(served.names) if served else None,
        "prices": prices if served else None,
        "windows": {
            name: [
                (w.id, int(w.start.timestamp()), int(w.end.timestamp()), w.shown()["end"])
                for w in _for_two_days(*of_cycle, now)
            ]
            for name, of_cycle in cycles.items()
        },
    }

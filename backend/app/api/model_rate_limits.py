"""Per-model rate limits the inference gateway enforces, as a user and the gateway read them.

They are set through ``subject_limits``. The gateway reads all rules and the owners of keys
through ``/api/external``, with ``rules_for_gateway`` and ``key_owners``.
"""

from collections import defaultdict
from dataclasses import asdict
from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import get_current_user
from app.clients.litellm import LiteLLMClient
from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_model_rate_limit import CustomModelRateLimit as Rule
from app.db.models.custom_user import CustomUser
from app.db.session import get_db, get_litellm_db
from app.services.model_budgets import ALL_MODELS, Subject, months, raises
from app.services.model_prices import current_prices
from app.services.model_rate_limits import (
    Caller,
    pick,
    served_models,
    source_of,
    team_names,
)

router = APIRouter(tags=["model-rate-limits"])

# ─── What applies to one user ─────────────────────────────────


def _applied(rule: Rule, *, team_id="", user_id="", key_hash="", key_alias=None, team_alias=None) -> dict:
    return {
        "rule_id": str(rule.id),
        "model": rule.model,
        "scope": rule.scope,
        "team_id": team_id,
        "team_alias": team_alias,
        "user_id": user_id,
        "key_hash": key_hash,
        "key_alias": key_alias,
        "rpm": rule.rpm,
        "tpm": rule.tpm,
        "source": source_of(rule),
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
    rules = await _by_model(
        db,
        Rule.team_id.in_(["", *teams]),
        Rule.user_id.in_(["", user_id]),
        Rule.key_hash.in_(["", *aliases]),
    )
    rows = []
    for of_model in rules.values():
        alone = pick(of_model, Caller(user_id=user_id, team_id="", key_hash=""))
        if "user" in alone:
            rows.append(_applied(alone["user"], user_id=user_id))
        for team in teams:
            picked = pick(of_model, Caller(user_id=user_id, team_id=team, key_hash=""))
            for scope in ("team_user", "team"):
                if scope in picked:
                    person = user_id if scope == "team_user" else ""
                    rows.append(_applied(picked[scope], team_id=team, team_alias=names.get(team), user_id=person))
        for rule in of_model:
            if rule.scope == "key":
                rows.append(_applied(rule, key_hash=rule.key_hash, key_alias=aliases.get(rule.key_hash)))
    return rows


@router.get("/api/me/model-rate-limits")
async def list_mine(
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    return {"limits": await applied_to_user(db, litellm_db, user.litellm_user_id or user.user_id)}


# ─── The gateway ──────────────────────────────────────────────


async def _budgets_now(db: AsyncSession) -> list[dict]:
    """Every budget, with the raises of members that last at this moment."""
    rows = await db.execute(
        select(Budget.model, Budget.scope, Budget.team_id, Budget.user_id, Budget.key_hash, Budget.nanos)
    )
    budgets = {(b.model, Subject(b.scope, b.team_id, b.user_id, b.key_hash)): b.nanos for b in rows}
    for member, nanos in (await raises(db)).items():
        line = (member, member._replace(user_id=""), Subject("team_user"))
        applied = next((budgets[ALL_MODELS, s] for s in line if (ALL_MODELS, s) in budgets), None)
        if applied is not None and applied < nanos:
            budgets[ALL_MODELS, member] = nanos
    return [{"model": model, **subject._asdict(), "nanos": nanos} for (model, subject), nanos in budgets.items()]


async def rules_for_gateway(db: AsyncSession, litellm: LiteLLMClient) -> dict:
    """Every limit and budget, the names a call may use for a model, and what is needed to count money.

    Names and prices are None as long as LiteLLM never answered. The gateway then keeps those it has.
    """
    rules = await db.execute(
        select(Rule.model, Rule.scope, Rule.team_id, Rule.user_id, Rule.key_hash, Rule.rpm, Rule.tpm)
    )
    served = await served_models(litellm)
    now = datetime.now(UTC)
    prices = {
        deployment_id: current_prices(deployment, now)
        for deployment in (served.deployments if served else [])
        if (deployment_id := (deployment.get("model_info") or {}).get("id"))
    }
    return {
        "rules": [dict(r._mapping) for r in rules],
        "budgets": await _budgets_now(db),
        "names": asdict(served.names) if served else None,
        "prices": prices if served else None,
        "months": months(now),
    }

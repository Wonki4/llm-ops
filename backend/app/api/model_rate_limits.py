"""Per-model rate limits the inference gateway enforces.

Super users set them. A user can read the ones that apply to them. The gateway reads all
rules and the owners of keys through ``/api/external``, with ``rules_for_gateway`` and ``key_owners``.
"""

import uuid
from collections import defaultdict
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import get_current_user, require_super_user
from app.clients.litellm import LiteLLMClient
from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_model_rate_limit import CustomModelRateLimit as Rule
from app.db.models.custom_user import CustomUser
from app.db.session import get_db, get_litellm_db
from app.services.model_budgets import months
from app.services.model_prices import current_prices
from app.services.model_rate_limits import Caller, pick, served_models, subject_error

router = APIRouter(tags=["model-rate-limits"])

# Rows of the "still in LiteLLM" list. It is a reading aid until those limits move here.
_LITELLM_ROWS = 200


class RuleBody(BaseModel):
    model: str = Field(max_length=256)
    scope: Literal["user", "team_user", "key", "team"]
    team_id: str = Field("", max_length=256)
    user_id: str = Field("", max_length=256)
    key_hash: str = Field("", max_length=64)
    rpm: int | None = Field(None, ge=1, le=10**12)
    tpm: int | None = Field(None, ge=1, le=10**12)

    @field_validator("model")
    @classmethod
    def _one_model(cls, value: str) -> str:
        value = value.strip()
        # "*" is kept for limits over all models. A comma separates models in a request.
        if not value or value == "*" or "," in value:
            raise ValueError("name one model")
        return value

    @model_validator(mode="after")
    def _subject_fits(self) -> "RuleBody":
        if error := subject_error(self.scope, self.team_id, self.user_id, self.key_hash):
            raise ValueError(error)
        return self

    @property
    def is_default(self) -> bool:
        return not (self.team_id or self.user_id or self.key_hash)


async def _team_names(litellm_db: AsyncSession, team_ids: set[str]) -> dict[str, str | None]:
    if not team_ids:
        return {}
    rows = await litellm_db.execute(
        text('SELECT team_id, team_alias FROM "LiteLLM_TeamTable" WHERE team_id = ANY(:ids)'), {"ids": list(team_ids)}
    )
    return {r.team_id: r.team_alias for r in rows}


async def _keys(litellm_db: AsyncSession, hashes: set[str]) -> dict[str, tuple[str | None, str | None]]:
    """(alias, owner) by key hash."""
    if not hashes:
        return {}
    rows = await litellm_db.execute(
        text('SELECT token, key_alias, user_id FROM "LiteLLM_VerificationToken" WHERE token = ANY(:ids)'),
        {"ids": list(hashes)},
    )
    return {r.token: (r.key_alias, r.user_id) for r in rows}


# ─── Rules of one model ───────────────────────────────────────


def _serialize(rule: Rule, teams: dict, keys: dict) -> dict:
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
        "rpm": rule.rpm,
        "tpm": rule.tpm,
        "updated_by": rule.updated_by,
        "updated_at": rule.updated_at.isoformat() if rule.updated_at else None,
    }


def _number(value: str | None) -> int | None:
    try:
        return int(float(value)) if value is not None else None
    except (ValueError, OverflowError):
        return None


async def _limits_in_litellm(litellm_db: AsyncSession, model: str) -> list[dict]:
    """Key and team limits for the model that LiteLLM enforces itself, next to the rules here."""
    rows = await litellm_db.execute(
        text(
            """
            SELECT * FROM (
                SELECT 'team' AS scope, team_id AS subject, coalesce(team_alias, team_id) AS name, NULL AS owner,
                       metadata->'model_rpm_limit'->>CAST(:model AS text) AS rpm,
                       metadata->'model_tpm_limit'->>CAST(:model AS text) AS tpm
                FROM "LiteLLM_TeamTable"
                UNION ALL
                SELECT 'key', token, key_alias, user_id,
                       metadata->'model_rpm_limit'->>CAST(:model AS text),
                       metadata->'model_tpm_limit'->>CAST(:model AS text)
                FROM "LiteLLM_VerificationToken"
            ) found WHERE rpm IS NOT NULL OR tpm IS NOT NULL ORDER BY scope DESC, name LIMIT :rows
            """
        ),
        {"model": model, "rows": _LITELLM_ROWS},
    )
    return [
        {
            "scope": r.scope,
            "subject": r.subject,
            "name": r.name,
            "owner": r.owner,
            "rpm": _number(r.rpm),
            "tpm": _number(r.tpm),
        }
        for r in rows
    ]


@router.get("/api/admin/model-rate-limits")
async def list_rules(
    model: str = Query(min_length=1, max_length=256),
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    rules = (
        await db.scalars(select(Rule).where(Rule.model == model).order_by(Rule.scope, Rule.team_id, Rule.user_id))
    ).all()
    teams = await _team_names(litellm_db, {r.team_id for r in rules if r.team_id})
    keys = await _keys(litellm_db, {r.key_hash for r in rules if r.key_hash})
    return {
        "rules": [_serialize(r, teams, keys) for r in rules],
        "litellm": await _limits_in_litellm(litellm_db, model),
    }


@router.put("/api/admin/model-rate-limits")
async def save_rule(
    body: RuleBody,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict | None:
    """Create or replace the rule for this model and subject. An empty default is no rule."""
    subject = body.model_dump(include={"model", "scope", "team_id", "user_id", "key_hash"})
    if body.is_default and body.rpm is None and body.tpm is None:
        await db.execute(delete(Rule).filter_by(**subject))
        await db.commit()
        return None
    values = {"rpm": body.rpm, "tpm": body.tpm, "updated_by": user.user_id}
    rule = (
        await db.scalars(
            insert(Rule)
            .values(id=uuid.uuid4(), **subject, **values)
            .on_conflict_do_update(
                constraint="uq_custom_model_rate_limit_subject", set_=values | {"updated_at": func.now()}
            )
            .returning(Rule),
            execution_options={"populate_existing": True},
        )
    ).one()
    await db.commit()
    teams = await _team_names(litellm_db, {rule.team_id} - {""})
    return _serialize(rule, teams, await _keys(litellm_db, {rule.key_hash} - {""}))


@router.delete("/api/admin/model-rate-limits/{rule_id}")
async def delete_rule(
    rule_id: uuid.UUID, user: CustomUser = Depends(require_super_user), db: AsyncSession = Depends(get_db)
) -> dict:
    deleted = await db.scalar(delete(Rule).where(Rule.id == rule_id).returning(Rule.id))
    await db.commit()
    if deleted is None:
        raise HTTPException(status_code=404, detail="Rate limit not found")
    return {"deleted": True, "id": str(rule_id)}


# ─── What applies to one user or team ─────────────────────────


def _source(rule: Rule) -> str:
    if rule.scope == "team_user" and rule.team_id and not rule.user_id:
        return "team"
    return "exception" if rule.team_id or rule.user_id or rule.key_hash else "default"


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
        "source": _source(rule),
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
    names = await _team_names(litellm_db, set(teams))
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


async def applied_to_team(db: AsyncSession, litellm_db: AsyncSession, team_id: str) -> list[dict]:
    """The team's own limit, the limit per member, and the members who have their own."""
    alias = (await _team_names(litellm_db, {team_id})).get(team_id)
    rows = []
    for of_model in (
        await _by_model(db, Rule.team_id.in_(["", team_id]), Rule.scope.in_(["team", "team_user"]))
    ).values():
        # No portal user has an empty id, so a placeholder finds the limit of a member without an exception.
        picked = pick(
            [r for r in of_model if not r.user_id], Caller(user_id="any member", team_id=team_id, key_hash="")
        )
        rows += [_applied(rule, team_id=team_id, team_alias=alias) for rule in picked.values()]
        rows += [_applied(r, team_id=team_id, team_alias=alias, user_id=r.user_id) for r in of_model if r.user_id]
    return rows


@router.get("/api/admin/model-rate-limits/applied")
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
        return {"limits": await applied_to_user(db, litellm_db, user_id)}
    return {"limits": await applied_to_team(db, litellm_db, team_id)}


@router.get("/api/me/model-rate-limits")
async def list_mine(
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    return {"limits": await applied_to_user(db, litellm_db, user.litellm_user_id or user.user_id)}


# ─── The gateway ──────────────────────────────────────────────


async def rules_for_gateway(db: AsyncSession, litellm: LiteLLMClient) -> dict:
    """Every limit and budget, the names a call may use for a model, and what is needed to count money.

    Names and prices are None as long as LiteLLM never answered. The gateway then keeps those it has.
    """
    rules = await db.execute(
        select(Rule.model, Rule.scope, Rule.team_id, Rule.user_id, Rule.key_hash, Rule.rpm, Rule.tpm)
    )
    budgets = await db.execute(
        select(Budget.model, Budget.scope, Budget.team_id, Budget.user_id, Budget.key_hash, Budget.nanos)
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
        "budgets": [dict(b._mapping) for b in budgets],
        "names": asdict(served.names) if served else None,
        "prices": prices if served else None,
        "months": months(now),
    }

"""LiteLLM's own budget, TPM and RPM of a subject.

LiteLLM keeps applying them next to the gateway's. A budget over all models is therefore saved in
both, so that the two never tell a person different things. TPM and RPM over all models are only
LiteLLM's.
"""

import logging
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.litellm import LiteLLMClient
from app.services.budget_periods import MONTH
from app.services.model_budgets import BUDGET_BOUND, Subject
from app.services.personal_access import NO_DEFAULT_MODELS

logger = logging.getLogger(__name__)

# LiteLLM reads an empty value of one member as "the team's value for each member". These say "no limit".
NO_BUDGET = BUDGET_BOUND
NO_RATE = 10**12

UNCHANGED: Any = object()

Rate = tuple[int | None, int | None]  # TPM, RPM


def limit_or_none(value: float | None, none: float) -> float | None:
    return None if value is None or value >= none else value


@dataclass(frozen=True)
class Totals:
    """What LiteLLM applies to a subject over all models, and which models it may call."""

    name: str
    models: list[str] = field(default_factory=list)
    budget: float | None = None
    spent: float | None = None
    tpm: int | None = None
    rpm: int | None = None
    own: bool = False  # one member: they have values of their own
    unlimited: bool = False  # one member: their own budget is "no limit"
    common: "Totals | None" = None  # one member: what the team has for each member
    model_tpm: dict[str, int] = field(default_factory=dict)
    model_rpm: dict[str, int] = field(default_factory=dict)
    owner: str = ""  # of a key
    team_id: str = ""

    @property
    def applied_budget(self) -> float | None:
        """A member without a budget of their own has the team's."""
        if self.budget is None and not self.unlimited and self.common:
            return self.common.budget
        return self.budget


def keeps_budget(subject: Subject) -> bool:
    """Whether LiteLLM has a place for this budget that means the same.

    A person's budget there also counts their team keys, and nothing there applies to everyone.
    """
    return subject.scope != "user" and any(subject[1:])


# ─── Reading ──────────────────────────────────────────────────

_LIMITS = "max_budget, spend, tpm_limit, rpm_limit"


def _of_row(row: Any) -> dict:
    metadata = row.metadata or {}
    return {
        "models": list(row.models or []),
        "budget": row.max_budget,
        "spent": row.spend or 0.0,
        "tpm": row.tpm_limit,
        "rpm": row.rpm_limit,
        "model_tpm": metadata.get("model_tpm_limit") or {},
        "model_rpm": metadata.get("model_rpm_limit") or {},
    }


async def _team(litellm_db: AsyncSession, team_id: str) -> Any:
    return (
        await litellm_db.execute(
            text(
                f"SELECT team_alias, metadata, models, members, admins, {_LIMITS} "
                'FROM "LiteLLM_TeamTable" WHERE team_id = :id'
            ),
            {"id": team_id},
        )
    ).first()


async def _each_member(litellm_db: AsyncSession, team_id: str, team: Any) -> Totals:
    row = (
        await litellm_db.execute(
            text('SELECT max_budget, tpm_limit, rpm_limit FROM "LiteLLM_BudgetTable" WHERE budget_id = :id'),
            {"id": _common_id(team)},
        )
    ).first()
    return Totals(
        name=team.team_alias or team_id,
        models=list(team.models or []),
        budget=limit_or_none(row and row.max_budget, NO_BUDGET),
        tpm=limit_or_none(row and row.tpm_limit, NO_RATE),
        rpm=limit_or_none(row and row.rpm_limit, NO_RATE),
        team_id=team_id,
    )


def _common_id(team: Any) -> str | None:
    return (team.metadata or {}).get("team_member_budget_id")


async def members_totals(litellm_db: AsyncSession, team_id: str, user_ids: list[str]) -> dict[str, Totals]:
    """The values of each of these people in the team. Those who are not in it are left out."""
    team = await _team(litellm_db, team_id)
    return {} if team is None else await _members(litellm_db, team_id, user_ids, team)


async def _members(litellm_db: AsyncSession, team_id: str, user_ids: list[str], team: Any) -> dict[str, Totals]:
    rows = await litellm_db.execute(
        text(
            """
            SELECT a.user_id, m.spend, m.budget_id, b.max_budget, b.tpm_limit, b.rpm_limit
            FROM (SELECT DISTINCT unnest(CAST(:users AS text[])) AS user_id) a
            LEFT JOIN "LiteLLM_TeamMembership" m ON m.team_id = :team AND m.user_id = a.user_id
            LEFT JOIN "LiteLLM_BudgetTable" b ON b.budget_id = m.budget_id
            WHERE m.user_id IS NOT NULL OR a.user_id = ANY(:listed) OR EXISTS (
                SELECT 1 FROM "LiteLLM_UserTable" u WHERE u.user_id = a.user_id AND :team = ANY(u.teams)
            )
            """
        ),
        {"users": user_ids, "team": team_id, "listed": [*(team.members or []), *(team.admins or [])]},
    )
    common = await _each_member(litellm_db, team_id, team)
    found = {}
    for row in rows:
        own = bool(row.budget_id) and row.budget_id != _common_id(team)
        budget, tpm, rpm = (row.max_budget, row.tpm_limit, row.rpm_limit) if own else (None, None, None)
        found[row.user_id] = Totals(
            name=row.user_id,
            models=common.models,
            budget=limit_or_none(budget, NO_BUDGET),
            spent=row.spend or 0.0,
            tpm=limit_or_none(tpm, NO_RATE),
            rpm=limit_or_none(rpm, NO_RATE),
            own=own,
            unlimited=budget is not None and budget >= NO_BUDGET,
            common=common,
            team_id=team_id,
        )
    return found


async def members_with_own_values(litellm_db: AsyncSession, team_id: str) -> set[str]:
    rows = await litellm_db.scalars(
        text(
            """
            SELECT m.user_id FROM "LiteLLM_TeamMembership" m
            JOIN "LiteLLM_TeamTable" t ON t.team_id = m.team_id
            JOIN "LiteLLM_BudgetTable" b ON b.budget_id = m.budget_id
            WHERE m.team_id = :team AND m.budget_id IS DISTINCT FROM t.metadata->>'team_member_budget_id'
              AND coalesce(b.max_budget, b.tpm_limit, b.rpm_limit) IS NOT NULL
            """
        ),
        {"team": team_id},
    )
    return set(rows)


async def totals_of(litellm_db: AsyncSession, subject: Subject) -> Totals | None:
    """None when LiteLLM has no such team, member or key. A person it does not know has no values yet."""
    if subject.scope == "key":
        key = (
            await litellm_db.execute(
                text(
                    f"SELECT key_alias, user_id, team_id, metadata, models, {_LIMITS} "
                    'FROM "LiteLLM_VerificationToken" WHERE token = :key'
                ),
                {"key": subject.key_hash},
            )
        ).first()
        return key and Totals(
            name=key.key_alias or "", owner=key.user_id or "", team_id=key.team_id or "", **_of_row(key)
        )
    if subject.scope == "user":
        user = (
            await litellm_db.execute(
                text(f'SELECT NULL AS metadata, models, {_LIMITS} FROM "LiteLLM_UserTable" WHERE user_id = :id'),
                {"id": subject.user_id},
            )
        ).first()
        return Totals(name=subject.user_id, **(_of_row(user) if user else {"spent": 0.0}))
    team = await _team(litellm_db, subject.team_id)
    if team is None:
        return None
    if subject.scope == "team":
        return Totals(name=team.team_alias or subject.team_id, team_id=subject.team_id, **_of_row(team))
    if subject.user_id:
        return (await _members(litellm_db, subject.team_id, [subject.user_id], team)).get(subject.user_id)
    return await _each_member(litellm_db, subject.team_id, team)


# ─── Saving ───────────────────────────────────────────────────


async def write_user_row(
    litellm: LiteLLMClient, litellm_db: AsyncSession, user_id: str, email: str | None, fields: dict
) -> None:
    """Write a person's row in LiteLLM. None clears a value."""
    given = {name: value for name, value in fields.items() if value is not None}
    exists = (
        await litellm_db.execute(text('SELECT 1 FROM "LiteLLM_UserTable" WHERE user_id = :uid'), {"uid": user_id})
    ).scalar_one_or_none()
    if exists is None:
        # Someone who never made a key has no row yet. Without models LiteLLM would allow every one.
        await litellm.create_user(user_id, email, **{"models": [NO_DEFAULT_MODELS], **given})
        return
    # First, also with nothing to set: when LiteLLM does not answer, nothing may have changed.
    await litellm.update_user(user_id, **given)
    if cleared := [name for name in fields if name not in given]:
        # /user/update leaves out what is null. The names come from the code, never from a request.
        columns = ", ".join(f"{name} = NULL" for name in cleared)
        await litellm_db.execute(
            text(f'UPDATE "LiteLLM_UserTable" SET {columns} WHERE user_id = :uid'), {"uid": user_id}
        )
        await litellm_db.commit()
        try:
            await litellm.update_user(user_id, **given)  # makes LiteLLM read the row again
        except httpx.HTTPError:
            logger.warning("LiteLLM reads the cleared values of a person only once its copy is old", exc_info=True)


def _values(budget_name: str, duration_name: str, rate_names: tuple[str, str], budget: Any, rate: Any) -> dict:
    fields: dict = {}
    if budget is not UNCHANGED:
        fields[budget_name] = budget
        if budget is not None:
            fields[duration_name] = MONTH
    if rate is not UNCHANGED:
        fields.update(zip(rate_names, rate, strict=True))
    return fields


# What a row of LiteLLM_BudgetTable says about itself, and the limits the portal sets.
_KNOWN = [
    *("budget_id", "budget_reset_at", "created_at", "created_by", "updated_at", "updated_by"),
    *("max_budget", "budget_duration", "tpm_limit", "rpm_limit"),
]


async def _write_member(
    litellm: LiteLLMClient, litellm_db: AsyncSession, subject: Subject, now: Totals, budget: Any, rate: Any, reset: bool
) -> None:
    common = now.common or Totals("")
    if reset:
        # LiteLLM reads an empty TPM and RPM of a member as no limit, unlike an empty budget.
        await litellm.patch_team_member(
            subject.team_id,
            subject.user_id,
            max_budget_in_team=None,
            budget_duration=None,
            tpm_limit=common.tpm,
            rpm_limit=common.rpm,
        )
        # From here they follow the team's own row, unless theirs says something the portal does not know.
        await litellm_db.execute(
            text(
                """
                UPDATE "LiteLLM_TeamMembership" m SET budget_id = c.id
                FROM (SELECT metadata->>'team_member_budget_id' AS id FROM "LiteLLM_TeamTable" WHERE team_id = :team) c
                WHERE m.team_id = :team AND m.user_id = :user AND c.id IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM "LiteLLM_BudgetTable" b, jsonb_each(to_jsonb(b)) v
                    WHERE b.budget_id = m.budget_id AND v.key <> ALL(:known)
                      AND v.value NOT IN ('null'::jsonb, '[]'::jsonb, '{}'::jsonb)
                )
                """
            ),
            {"team": subject.team_id, "user": subject.user_id, "known": _KNOWN},
        )
        await litellm_db.commit()
        return
    if budget is None and common.budget is not None:
        budget = NO_BUDGET
    if rate is not UNCHANGED:
        behind = (common.tpm, common.rpm)
        rate = tuple(NO_RATE if v is None and c is not None else v for v, c in zip(rate, behind, strict=True))
    fields = _values("max_budget_in_team", "budget_duration", ("tpm_limit", "rpm_limit"), budget, rate)
    if fields and budget is UNCHANGED and not now.own and common.budget is not None:
        # Their first own value copies the team's budget, which would then no longer follow the team's.
        fields["max_budget_in_team"] = None
    if fields:
        await litellm.patch_team_member(subject.team_id, subject.user_id, **fields)


async def write_totals(
    litellm: LiteLLMClient,
    litellm_db: AsyncSession,
    subject: Subject,
    now: Totals,
    *,
    budget: float | None = UNCHANGED,
    rate: Rate = UNCHANGED,
    reset: bool = False,
    email: str | None = None,
) -> None:
    """Save the values over all models in LiteLLM. None is no limit, ``reset`` removes the subject's own values."""
    if subject.scope == "team_user" and subject.user_id:
        return await _write_member(litellm, litellm_db, subject, now, budget, rate, reset)
    if reset:
        budget, rate = None, (None, None)
    if subject.scope == "user":
        if rate is not UNCHANGED:
            fields = dict(zip(("tpm_limit", "rpm_limit"), rate, strict=True))
            await write_user_row(litellm, litellm_db, subject.user_id, email, fields)
        return None
    if subject.scope == "team_user":
        rates = ("team_member_tpm_limit", "team_member_rpm_limit")
        fields = _values("team_member_budget", "team_member_budget_duration", rates, budget, rate)
    else:
        fields = _values("max_budget", "budget_duration", ("tpm_limit", "rpm_limit"), budget, rate)
    if not fields:
        return None
    if subject.scope == "key":
        await litellm.update_key(subject.key_hash, **fields)
    else:
        await litellm.update_team(subject.team_id, **fields)
    return None

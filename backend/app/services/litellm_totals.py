"""LiteLLM's own budget, TPM and RPM of a subject.

LiteLLM keeps applying them next to the gateway's. What is set over all models is therefore saved in
both, so that the two never tell a person different things.

LiteLLM starts a budget again when its reset date is over, and works out the next date from now
each time it is given a period. It therefore gets a period only when that changes, and a date that
is the end of the period here.
"""

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, NamedTuple

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.litellm import LiteLLMClient
from app.services.access_group_settings import GROUP
from app.services.budget_periods import Window, counts_days, known_period, window_until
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
    duration: str | None = None  # how often the budget starts again
    resets_at: datetime | None = None  # in UTC, without a time zone

    @property
    def applied(self) -> "Totals":
        """Where the budget comes from: a member without one of their own has the team's."""
        return self.common if self.budget is None and not self.unlimited and self.common else self

    @property
    def applied_budget(self) -> float | None:
        return self.applied.budget

    @property
    def _row(self) -> "Totals":
        """Where the period and the rate come from: a member with any value of their own has a row of their own."""
        return self if self.own or not self.common else self.common

    @property
    def rate(self) -> Rate:
        """The TPM and RPM that apply. In a member's own row nothing means no limit, unlike with a budget."""
        return self._row.tpm, self._row.rpm

    @property
    def own_rate(self) -> bool:
        """Whether that is the subject's own. The own row of a member may only hold a copy of the team's rate."""
        return self.rate != (self.common.rate if self.common else (None, None))

    def window(self, now: datetime) -> Window | None:
        """What LiteLLM adds the spend up over. None when that never starts again, or cannot be chosen here."""
        row = self._row
        period = known_period(row.duration)
        if period is None or (counts_days(period) and row.resets_at is None):
            return None
        return window_until(period, (row.resets_at or now).replace(tzinfo=UTC), now)

    def starts_again_for(self, window: Window, now: datetime) -> bool:
        """Whether LiteLLM has to forget what it holds as spent, to count over ``window``.

        That is so when some of it is from before. Once a period has ended all of it is, for the minutes
        until LiteLLM looks at the date.
        """
        ends, held = self._row.resets_at, self.window(now)
        is_over = ends is not None and ends.replace(tzinfo=UTC) <= now
        return self.spent != 0 and (is_over or held is None or held.start < window.start)


def in_litellm(subject: Subject) -> bool:
    """Whether LiteLLM knows the subject. Nothing there applies to everyone, or to each person of a group."""
    return subject.scope != GROUP and any(subject[1:])


def keeps_budget(subject: Subject) -> bool:
    """Whether LiteLLM has a place for this budget that means the same.

    A person's budget there also counts their team keys. So does their rate, but that is saved there all the same.
    """
    return subject.scope != "user" and in_litellm(subject)


# ─── Reading ──────────────────────────────────────────────────

_LIMITS = "max_budget, spend, tpm_limit, rpm_limit, budget_duration, budget_reset_at"


def _of_row(row: Any) -> dict:
    metadata = row.metadata or {}
    return {
        "models": list(row.models or []),
        "budget": row.max_budget,
        "spent": row.spend or 0.0,
        "tpm": row.tpm_limit,
        "rpm": row.rpm_limit,
        "duration": row.budget_duration,
        "resets_at": row.budget_reset_at,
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
            text(
                "SELECT max_budget, tpm_limit, rpm_limit, budget_duration, budget_reset_at "
                'FROM "LiteLLM_BudgetTable" WHERE budget_id = :id'
            ),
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
        duration=row and row.budget_duration,
        resets_at=row and row.budget_reset_at,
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
            SELECT a.user_id, m.spend, m.budget_id, b.max_budget, b.tpm_limit, b.rpm_limit,
                   b.budget_duration, b.budget_reset_at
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
            duration=row.budget_duration if own else None,
            resets_at=row.budget_reset_at if own else None,
        )
    return found


class InTeam(NamedTuple):
    """A team of a person: what applies to it and to them in it, and how many keys of it they have."""

    team_id: str
    team: Totals
    member: Totals
    keys: int


async def teams_of_person(litellm_db: AsyncSession, user_id: str) -> list[InTeam]:
    """The budgets in all their teams, in one question. Models, TPM and RPM are left out."""
    rows = await litellm_db.execute(
        text(
            """
            SELECT t.team_id, t.max_budget, t.spend, t.budget_duration, t.budget_reset_at,
                   m.spend AS my_spend, m.budget_id IS DISTINCT FROM t.metadata->>'team_member_budget_id' AS is_own,
                   o.budget_id AS own_id, o.max_budget AS own_budget,
                   o.budget_duration AS own_duration, o.budget_reset_at AS own_reset_at,
                   e.max_budget AS each_budget, e.budget_duration AS each_duration, e.budget_reset_at AS each_reset_at,
                   coalesce(k.keys, 0) AS keys
            FROM "LiteLLM_UserTable" u
            JOIN "LiteLLM_TeamTable" t ON t.team_id = ANY(u.teams)
            LEFT JOIN "LiteLLM_TeamMembership" m ON m.team_id = t.team_id AND m.user_id = u.user_id
            LEFT JOIN "LiteLLM_BudgetTable" o ON o.budget_id = m.budget_id
            LEFT JOIN "LiteLLM_BudgetTable" e ON e.budget_id = t.metadata->>'team_member_budget_id'
            LEFT JOIN (
                SELECT team_id, count(*) AS keys FROM "LiteLLM_VerificationToken" WHERE user_id = :user GROUP BY team_id
            ) k ON k.team_id = t.team_id
            WHERE u.user_id = :user
            """
        ),
        {"user": user_id},
    )
    found = []
    for row in rows:
        own = row.own_id is not None and row.is_own
        each = Totals(
            name=row.team_id,
            budget=limit_or_none(row.each_budget, NO_BUDGET),
            duration=row.each_duration,
            resets_at=row.each_reset_at,
        )
        member = Totals(
            name=user_id,
            budget=limit_or_none(row.own_budget, NO_BUDGET) if own else None,
            spent=row.my_spend or 0.0,
            own=own,
            unlimited=own and row.own_budget is not None and row.own_budget >= NO_BUDGET,
            common=each,
            duration=row.own_duration if own else None,
            resets_at=row.own_reset_at if own else None,
        )
        team = Totals(
            name=row.team_id,
            budget=row.max_budget,
            spent=row.spend or 0.0,
            duration=row.budget_duration,
            resets_at=row.budget_reset_at,
        )
        found.append(InTeam(row.team_id, team, member, row.keys))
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


async def people_totals(litellm_db: AsyncSession, user_ids: Iterable[str]) -> dict[str, Totals]:
    """The values of each of these people. Those LiteLLM does not know are left out."""
    rows = await litellm_db.execute(
        text(f'SELECT user_id, NULL AS metadata, models, {_LIMITS} FROM "LiteLLM_UserTable" WHERE user_id = ANY(:ids)'),
        {"ids": list(user_ids)},
    )
    return {row.user_id: Totals(name=row.user_id, **_of_row(row)) for row in rows}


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
        nobody = Totals(name=subject.user_id, spent=0.0)
        return (await people_totals(litellm_db, [subject.user_id])).get(subject.user_id, nobody)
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


def _values(
    budget_name: str, duration_name: str, rate_names: tuple[str, str], budget: Any, period: str | None, rate: Any
) -> dict:
    fields: dict = {}
    if budget is not UNCHANGED:
        fields[budget_name] = budget
        if period is not None:
            fields[duration_name] = period
    if rate is not UNCHANGED:
        fields.update(zip(rate_names, rate, strict=True))
    return fields


# What a row of LiteLLM_BudgetTable says about itself, and the limits the portal sets.
_KNOWN = [
    *("budget_id", "budget_reset_at", "created_at", "created_by", "updated_at", "updated_by"),
    *("max_budget", "budget_duration", "tpm_limit", "rpm_limit"),
]


def new_period(now: Totals, window: Window | None, at: datetime) -> str | None:
    """The period LiteLLM has to be told. None when it counts over this window already."""
    if window is None or (now.window(at) == window and (now.own or now.common is None)):
        return None
    return window.period


async def start_with(
    litellm_db: AsyncSession, subject: Subject, now: Totals, window: Window, at: datetime, raised: Iterable[str] = ()
) -> None:
    """After LiteLLM was given a period: have it start again when the budget here does.

    What it counted over a longer time would use up the new amount at once. LiteLLM starts by itself what is
    due, within minutes, so in that case the date is now. ``now`` are the values from before.
    """
    date = (at if now.starts_again_for(window, at) else window.end).astimezone(UTC).replace(tzinfo=None)
    who = {"team": subject.team_id, "user": subject.user_id, "key": subject.key_hash}
    if subject.scope == "key":
        change = 'UPDATE "LiteLLM_VerificationToken" SET budget_reset_at = :date WHERE token = :key'
    elif subject.scope == "team":
        change = 'UPDATE "LiteLLM_TeamTable" SET budget_reset_at = :date WHERE team_id = :team'
    elif subject.user_id:
        change = """
            UPDATE "LiteLLM_BudgetTable" SET budget_reset_at = :date WHERE budget_id IN (
                SELECT m.budget_id FROM "LiteLLM_TeamMembership" m JOIN "LiteLLM_TeamTable" t USING (team_id)
                WHERE m.team_id = :team AND m.user_id = :user
                  AND m.budget_id IS DISTINCT FROM t.metadata->>'team_member_budget_id'
            )"""
    else:
        # Also the members with only a rate of their own, or a raise: LiteLLM keeps their period apart.
        change = """
            UPDATE "LiteLLM_BudgetTable" SET budget_reset_at = :date, budget_duration = :period WHERE budget_id IN (
                SELECT metadata->>'team_member_budget_id' FROM "LiteLLM_TeamTable" WHERE team_id = :team
                UNION ALL
                SELECT m.budget_id FROM "LiteLLM_TeamMembership" m JOIN "LiteLLM_BudgetTable" b USING (budget_id)
                WHERE m.team_id = :team AND (b.max_budget IS NULL OR m.user_id = ANY(:raised))
            )"""
        who |= {"period": window.period, "raised": list(raised)}
    names = {name: value for name, value in who.items() if f":{name}" in change}
    await litellm_db.execute(text(change), names | {"date": date})
    await litellm_db.commit()


async def _write_member(
    litellm: LiteLLMClient,
    litellm_db: AsyncSession,
    subject: Subject,
    now: Totals,
    budget: Any,
    window: Window | None,
    rate: Any,
    reset: bool,
) -> None:
    common = now.common or Totals("")
    at = datetime.now(UTC)
    teams = common.window(at)
    if reset:
        # LiteLLM reads an empty TPM and RPM of a member as no limit, unlike an empty budget.
        await litellm.patch_team_member(
            subject.team_id,
            subject.user_id,
            max_budget_in_team=None,
            budget_duration=common.duration,
            tpm_limit=common.tpm,
            rpm_limit=common.rpm,
        )
        if teams:
            await start_with(litellm_db, subject, now, teams, at)
        # From here they follow the team's own row, unless theirs says something the portal does not know.
        moved = await litellm_db.execute(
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
        if moved.rowcount and now.own and teams and now.starts_again_for(teams, at):
            # The date of the team's row is everybody's, so it cannot start one member again.
            try:
                await litellm.reset_member_spend(subject.team_id, subject.user_id)
            except httpx.HTTPError:
                logger.warning("LiteLLM holds a member to their old count until the team's next one", exc_info=True)
        return
    if budget is None and common.budget is not None:
        budget = NO_BUDGET
    if rate is not UNCHANGED:
        behind = (common.tpm, common.rpm)
        rate = tuple(NO_RATE if v is None and c is not None else v for v, c in zip(rate, behind, strict=True))
    if budget is UNCHANGED or budget is None or budget == NO_BUDGET:
        window = None
    period = new_period(now, window, at)
    fields = _values("max_budget_in_team", "budget_duration", ("tpm_limit", "rpm_limit"), budget, period, rate)
    if fields and budget is UNCHANGED and not now.own and common.budget is not None:
        # Their first own value copies the team's budget, which would then no longer follow the team's.
        fields["max_budget_in_team"] = None
        if teams:
            window, period = teams, teams.period
            fields["budget_duration"] = period
    if fields:
        await litellm.patch_team_member(subject.team_id, subject.user_id, **fields)
    if period:
        await start_with(litellm_db, subject, now, window, at)


async def give_member(
    litellm: LiteLLMClient, litellm_db: AsyncSession, member: Subject, now: Totals, budget: float, **rate: int | None
) -> None:
    """Another amount for one member, over the period LiteLLM has for them. A rate that is None stays."""
    at = datetime.now(UTC)
    window = None if now.own else now.window(at)
    if window is None:
        await litellm.update_team_member(member.team_id, member.user_id, max_budget_in_team=budget, **rate)
        return
    # Their first own row would start a number of days again.
    given = {name: value for name, value in rate.items() if value is not None}
    fields = {"max_budget_in_team": budget, "budget_duration": window.period, **given}
    await litellm.patch_team_member(member.team_id, member.user_id, **fields)
    await start_with(litellm_db, member, now, window, at)


async def follow_the_team(litellm: LiteLLMClient, litellm_db: AsyncSession, member: Subject, now: Totals) -> None:
    """One member has the team's budget again, and keeps their own TPM and RPM."""
    at, common = datetime.now(UTC), now.common or Totals("")
    window = common.window(at)
    fields = {} if window and now.window(at) == window else {"budget_duration": common.duration}
    await litellm.patch_team_member(member.team_id, member.user_id, max_budget_in_team=None, **fields)
    if fields and window:
        await start_with(litellm_db, member, now, window, at)


async def write_totals(
    litellm: LiteLLMClient,
    litellm_db: AsyncSession,
    subject: Subject,
    now: Totals,
    *,
    budget: float | None = UNCHANGED,
    window: Window | None = None,
    rate: Rate = UNCHANGED,
    reset: bool = False,
    email: str | None = None,
    raised: Iterable[str] = (),
    own_rates: Iterable[str] = (),
) -> None:
    """Save the values over all models in LiteLLM. None is no limit, ``reset`` removes the subject's own values.

    ``window`` is what the budget counts over now, ``raised`` are the members who follow the team's but for a raise,
    ``own_rates`` those who have a TPM and RPM of their own here.
    """
    if subject.scope == "team_user" and subject.user_id:
        return await _write_member(litellm, litellm_db, subject, now, budget, window, rate, reset)
    if reset:
        budget, rate = None, (None, None)
    if subject.scope == "user":
        if rate is not UNCHANGED:
            fields = dict(zip(("tpm_limit", "rpm_limit"), rate, strict=True))
            await write_user_row(litellm, litellm_db, subject.user_id, email, fields)
        return None
    at = datetime.now(UTC)
    period = None if budget is UNCHANGED or budget is None else new_period(now, window, at)
    if subject.scope == "team_user":
        rates = ("team_member_tpm_limit", "team_member_rpm_limit")
        fields = _values("team_member_budget", "team_member_budget_duration", rates, budget, period, rate)
    else:
        fields = _values("max_budget", "budget_duration", ("tpm_limit", "rpm_limit"), budget, period, rate)
    if not fields:
        return None
    if subject.scope == "key":
        await litellm.update_key(subject.key_hash, **fields)
    else:
        await litellm.update_team(subject.team_id, **fields)
    if period:
        await start_with(litellm_db, subject, now, window, at, raised)
    if subject.scope == "team_user" and rate is not UNCHANGED:
        await _pass_on_rate(litellm_db, subject.team_id, now.rate, rate, own_rates)
    return None


async def _pass_on_rate(
    litellm_db: AsyncSession, team_id: str, before: Rate, rate: Rate, own_rates: Iterable[str]
) -> None:
    """Members with an own budget have a copy of the common rate in their row. Without this it stays the old one.

    A row that several people share, as older versions left them, may belong to another team too and is not changed.
    """
    await litellm_db.execute(
        text(
            """
            WITH theirs AS (
                SELECT m.budget_id FROM "LiteLLM_TeamMembership" m JOIN "LiteLLM_TeamTable" t USING (team_id)
                WHERE m.team_id = :team AND m.user_id <> ALL(:own)
                  AND m.budget_id IS DISTINCT FROM t.metadata->>'team_member_budget_id'
            ), alone AS (
                SELECT budget_id FROM "LiteLLM_TeamMembership" WHERE budget_id IN (SELECT budget_id FROM theirs)
                GROUP BY budget_id HAVING count(*) = 1
            )
            UPDATE "LiteLLM_BudgetTable" b SET tpm_limit = :tpm, rpm_limit = :rpm FROM alone
            WHERE b.budget_id = alone.budget_id
              AND b.tpm_limit IS NOT DISTINCT FROM :old_tpm AND b.rpm_limit IS NOT DISTINCT FROM :old_rpm
            """
        ),
        {
            "team": team_id,
            "own": list(own_rates),
            **dict(zip(("tpm", "rpm"), rate, strict=True)),
            **dict(zip(("old_tpm", "old_rpm"), before, strict=True)),
        },
    )
    await litellm_db.commit()

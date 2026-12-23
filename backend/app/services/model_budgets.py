"""What was spent in a month: written down from the gateways' batches, and added up per subject.

Money is counted in nano-dollars. A budget is held against the sums of ``spend_of``.
"""

from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.custom_member_budget_boost import CustomMemberBudgetBoost as Boost
from app.db.models.custom_model_spend import CustomModelSpend as Spend
from app.db.models.custom_model_spend import CustomSpendBatch
from app.jobs.apply_cost_schedule import schedule_tz
from app.services.model_rate_limits import key_owners

DOLLAR = 10**9
BUDGET_BOUND = 10**9  # a budget is less than this, in dollars. More does not fit nano-dollars in 64 bits.
ALL_MODELS = "*"

_NUMBERS = ("nanos", "requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


class Subject(NamedTuple):
    """Whose spend is added up. A user is their personal keys, a team_user their keys in that team."""

    scope: str
    team_id: str = ""
    user_id: str = ""
    key_hash: str = ""


class SpendRow(NamedTuple):
    """What a gateway counted. The owner is None when it did not know whose key it was."""

    month: str
    key_hash: str
    user_id: str | None
    team_id: str | None
    model: str
    deployment_id: str
    nanos: int
    requests: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int


def months(now: datetime, count: int = 3) -> list[tuple[str, int]]:
    """This month and the next ones, each with the second (Unix time) it ends."""
    first = now.astimezone(schedule_tz()).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    found = []
    for _ in range(count):
        following = (first + timedelta(days=32)).replace(day=1)
        found.append((f"{first:%Y-%m}", int(following.timestamp())))
        first = following
    return found


def this_month(now: datetime) -> tuple[str, str]:
    """The month spend counts for, and the date it starts again from nothing."""
    month, ends_at = months(now, 1)[0]
    return month, datetime.fromtimestamp(ends_at, schedule_tz()).date().isoformat()


def dollars(nanos: int | None) -> float | None:
    return None if nanos is None else nanos / DOLLAR


async def raises(db: AsyncSession, team_id: str | None = None) -> dict[Subject, int]:
    """The members whose budget over all models is raised for a time, with the raised amount.

    A raise only lifts a budget: nobody gets one through it, and a higher one stays.
    """
    where = [
        Boost.status == "active",
        Boost.expires_at > datetime.now(UTC),
        Boost.boost_max_budget < BUDGET_BOUND,
    ]
    if team_id is not None:
        where.append(Boost.team_id == team_id)
    rows = await db.execute(select(Boost.team_id, Boost.user_id, Boost.boost_max_budget).where(*where))
    return {Subject("team_user", team, user): round(amount * DOLLAR) for team, user, amount in rows}


# ─── Writing ──────────────────────────────────────────────────


def _clean(name: str) -> str:
    """Callers choose names. One that PostgreSQL cannot store would keep its whole batch out."""
    return name.replace("\x00", "").encode("utf-8", "ignore").decode()[:256]


async def add_spend(db: AsyncSession, litellm_db: AsyncSession, batch_id: str, rows: list[SpendRow]) -> bool:
    """Add a gateway's batch once. False when it was added before."""
    new = await db.scalar(
        insert(CustomSpendBatch).values(id=batch_id).on_conflict_do_nothing().returning(CustomSpendBatch.id)
    )
    if new is None:
        await db.rollback()
        return False
    unknown = {r.key_hash for r in rows if r.user_id is None or r.team_id is None}
    owners = await key_owners(litellm_db, list(unknown)) if unknown else {}
    sums: dict[tuple, list[int]] = defaultdict(lambda: [0] * len(_NUMBERS))
    for r in rows:
        user, team = owners.get(r.key_hash, ("", "")) if r.key_hash in unknown else (r.user_id, r.team_id)
        numbers = sums[r.month, r.key_hash, *map(_clean, (user, team, r.model, r.deployment_id))]
        for i, number in enumerate(r[-len(_NUMBERS) :]):
            numbers[i] += number
    if sums:
        # In one order, so that two batches never wait for each other's rows.
        ordered = [(*subject, *numbers) for subject, numbers in sorted(sums.items())]
        await db.execute(_ADD, dict(zip(_ADD_COLUMNS, map(list, zip(*ordered, strict=True)), strict=True)))
    old = select(CustomSpendBatch.id).where(CustomSpendBatch.received_at < datetime.now(UTC) - timedelta(days=1))
    await db.execute(delete(CustomSpendBatch).where(CustomSpendBatch.id.in_(old.with_for_update(skip_locked=True))))
    await db.commit()
    return True


_KEYS = ("month", "key_hash", "user_id", "team_id", "model", "deployment_id")
_ADD_COLUMNS = (*_KEYS, *_NUMBERS)
_ADD = text(
    f"""
    INSERT INTO custom_model_spend AS s ({", ".join(_ADD_COLUMNS)})
    SELECT * FROM unnest({", ".join(f"CAST(:{c} AS {'text' if c in _KEYS else 'bigint'}[])" for c in _ADD_COLUMNS)})
    ON CONFLICT ({", ".join(_KEYS)}) DO UPDATE SET {", ".join(f"{n} = s.{n} + excluded.{n}" for n in _NUMBERS)}
    """
)


# ─── Adding up ────────────────────────────────────────────────


async def spend_of(db: AsyncSession, month: str, subjects: Iterable[Subject]) -> dict[Subject, dict[str, int]]:
    """Nano-dollars by model for each subject. Models it did not use are left out."""
    found: dict[Subject, dict[str, int]] = {s: {} for s in subjects}
    asked: dict[str, set[Subject]] = defaultdict(set)
    for subject in found:
        asked[subject.scope].add(subject)
    for scope, group in asked.items():
        teams, users, keys = ({s[i] for s in group} for i in (1, 2, 3))
        by, where = {
            "user": ([Spend.user_id], [Spend.team_id == "", Spend.user_id.in_(users)]),
            "team_user": ([Spend.team_id, Spend.user_id], [Spend.team_id.in_(teams), Spend.user_id.in_(users)]),
            "key": ([Spend.key_hash], [Spend.key_hash.in_(keys)]),
            "team": ([Spend.team_id], [Spend.team_id.in_(teams)]),
        }[scope]
        if scope in ("team_user", "team"):
            where.append(Spend.team_id != "")  # lets PostgreSQL use the index over teams
        rows = await db.execute(
            select(*by, Spend.model, func.sum(Spend.nanos))
            .where(Spend.month == month, *where)
            .group_by(*by, Spend.model)
        )
        for *names, model, nanos in rows:
            subject = Subject(scope, **{column.key: name for column, name in zip(by, names, strict=True)})
            if subject in found:  # a team and a user that were asked for apart may meet here
                found[subject][model] = int(nanos)
    return found

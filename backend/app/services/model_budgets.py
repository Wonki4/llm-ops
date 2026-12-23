"""What was spent: written down from the gateways' batches, and added up per subject for a window of time.

Money is counted in nano-dollars. A budget is held against the sums of ``spend_of``.
"""

from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from sqlalchemy import DateTime, String, bindparam, delete, func, select, text
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.custom_member_budget_boost import CustomMemberBudgetBoost as Boost
from app.db.models.custom_model_spend import CustomModelSpend as Spend
from app.db.models.custom_model_spend import CustomModelSpendDay, CustomModelSpendHour, CustomSpendBatch
from app.jobs.apply_cost_schedule import schedule_tz
from app.services.budget_periods import MONTH, MOST_DAYS, Window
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

    at: int  # the quarter of an hour (Unix time) the answers ended in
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


def _now() -> datetime:
    return datetime.now(UTC)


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
    of_time: dict[type, dict[tuple, int]] = {table: defaultdict(int) for table in _KEPT}
    now = _now()
    for r in rows:
        user, team = owners.get(r.key_hash, ("", ""))[:2] if r.key_hash in unknown else (r.user_id, r.team_id)
        user, team, model, deployment = map(_clean, (user, team, r.model, r.deployment_id))
        hour = datetime.fromtimestamp(r.at, schedule_tz()).replace(minute=0, second=0)
        numbers = sums[f"{hour:%Y-%m}", r.key_hash, user, team, model, deployment]
        for i, number in enumerate(r[-len(_NUMBERS) :]):
            numbers[i] += number
        for table, start in ((CustomModelSpendDay, hour.replace(hour=0)), (CustomModelSpendHour, hour)):
            if r.nanos and start > now - _KEPT[table]:
                of_time[table][start, r.key_hash, user, team, model] += r.nanos
                if team:
                    of_time[table][start, "", "", team, model] += r.nanos
    # In one order, so that two batches never wait for each other's rows.
    if sums:
        await db.execute(_ADD, _columns(_ADD_COLUMNS, [(*who, *numbers) for who, numbers in sorted(sums.items())]))
    for table, amounts in of_time.items():
        if amounts:
            rows_of_time = [(*who, nanos) for who, nanos in sorted(amounts.items())]
            await db.execute(_ADD_OF_TIME[table], _columns(_TIME_COLUMNS, rows_of_time))
        await db.execute(_CLEAR[table], {"before": now - _KEPT[table], "most": _CLEARED_AT_ONCE})
    old = select(CustomSpendBatch.id).where(CustomSpendBatch.received_at < datetime.now(UTC) - timedelta(days=1))
    await db.execute(delete(CustomSpendBatch).where(CustomSpendBatch.id.in_(old.with_for_update(skip_locked=True))))
    await db.commit()
    return True


def _columns(names: tuple[str, ...], rows: list[tuple]) -> dict[str, list]:
    return dict(zip(names, map(list, zip(*rows, strict=True)), strict=True))


_KEYS = ("month", "key_hash", "user_id", "team_id", "model", "deployment_id")
_ADD_COLUMNS = (*_KEYS, *_NUMBERS)
_ADD = text(
    f"""
    INSERT INTO custom_model_spend AS s ({", ".join(_ADD_COLUMNS)})
    SELECT * FROM unnest({", ".join(f"CAST(:{c} AS {'text' if c in _KEYS else 'bigint'}[])" for c in _ADD_COLUMNS)})
    ON CONFLICT ({", ".join(_KEYS)}) DO UPDATE SET {", ".join(f"{n} = s.{n} + excluded.{n}" for n in _NUMBERS)}
    """
)


# How long the rows of a day and of an hour can matter: a budget of 90 days, and one of 12 hours. The rest is
# for costs that arrive late.
_KEPT = {CustomModelSpendDay: timedelta(days=MOST_DAYS + 10), CustomModelSpendHour: timedelta(days=2)}
_CLEARED_AT_ONCE = 5000  # by every batch, of which there are 64 a minute

_TIME_KEYS = ("start", "key_hash", "user_id", "team_id", "model")
_TIME_COLUMNS = (*_TIME_KEYS, "nanos")
_TIME_TYPES = {"start": "timestamptz", "nanos": "bigint"}
_ADD_OF_TIME = {
    table: text(
        f"""
        INSERT INTO {table.__tablename__} AS s ({", ".join(_TIME_COLUMNS)})
        SELECT * FROM unnest({", ".join(f"CAST(:{c} AS {_TIME_TYPES.get(c, 'text')}[])" for c in _TIME_COLUMNS)})
        ON CONFLICT ({", ".join(_TIME_KEYS)}) DO UPDATE SET nanos = s.nanos + excluded.nanos
        """
    ).bindparams(bindparam("start", type_=ARRAY(DateTime(timezone=True))))
    for table in _KEPT
}
_CLEAR = {
    table: text(
        f"""
        DELETE FROM {table.__tablename__} WHERE ctid = ANY(ARRAY(
            SELECT ctid FROM {table.__tablename__} WHERE start <= :before
            ORDER BY start LIMIT :most FOR UPDATE SKIP LOCKED
        ))
        """
    )
    for table in _KEPT
}


# ─── Adding up ────────────────────────────────────────────────


async def spent_in(
    db: AsyncSession, asked: Iterable[tuple[Subject, Window]]
) -> dict[tuple[Subject, Window], dict[str, int]]:
    """``spend_of`` for subjects that each have their own window, or several."""
    of_window: dict[Window, set[Subject]] = defaultdict(set)
    for subject, window in asked:
        of_window[window].add(subject)
    return {
        (subject, window): spent
        for window, subjects in of_window.items()
        for subject, spent in (await spend_of(db, window, subjects)).items()
    }


def _rows_of(window: Window) -> tuple[type, list]:
    """The table that adds up to a window, and which of its rows are in it."""
    if window.period == MONTH:
        return Spend, [Spend.month == window.month]
    table = CustomModelSpendHour if window.has_hours else CustomModelSpendDay
    return table, [table.start.in_(window.starts())]  # not a range: PostgreSQL would read all of it


async def spend_of(db: AsyncSession, window: Window, subjects: Iterable[Subject]) -> dict[Subject, dict[str, int]]:
    """Nano-dollars by model for each subject. Models it did not use are left out."""
    table, in_window = _rows_of(window)
    found: dict[Subject, dict[str, int]] = {s: {} for s in subjects}
    asked: dict[str, set[Subject]] = defaultdict(set)
    for subject in found:
        asked[subject.scope].add(subject)
    for scope, group in asked.items():
        teams, users, keys = ([s[i] for s in group] for i in (1, 2, 3))
        by, where = {
            "user": ([table.user_id], [table.team_id == "", table.user_id.in_(users)]),
            "team_user": ([table.team_id, table.user_id], _are_members(table, teams, users)),
            "key": ([table.key_hash], [table.key_hash.in_(keys)]),
            "team": ([table.team_id], [table.team_id.in_(teams)]),
        }[scope]
        if scope == "team" and table is not Spend:
            where += [table.key_hash == "", table.user_id == ""]
        elif scope in ("team_user", "team"):
            where.append(table.team_id != "")  # lets PostgreSQL use the index over teams
        rows = await db.execute(
            select(*by, table.model, func.sum(table.nanos)).where(*in_window, *where).group_by(*by, table.model)
        )
        for *names, model, nanos in rows:
            subject = Subject(scope, **{column.key: name for column, name in zip(by, names, strict=True)})
            found[subject][model] = int(nanos)
    return found


def _are_members(table, teams: list[str], users: list[str]) -> list:
    """That a row is of one of these teams and of the user beside it.

    Two lists of names would have PostgreSQL look for every user in every team, on every day.
    """
    names = [bindparam(None, x, ARRAY(String), unique=True) for x in (teams, users)]
    asked = func.unnest(*names).table_valued("team", "person").render_derived(name="asked")
    return [table.team_id == asked.c.team, table.user_id == asked.c.person]

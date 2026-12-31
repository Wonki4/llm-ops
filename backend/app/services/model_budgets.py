"""What was spent: written down from the gateways' batches, and added up per subject for a window of time.

Money is counted in nano-dollars. A budget is held against the sums of ``spend_of``.
"""

import json
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

from sqlalchemy import BigInteger, DateTime, String, and_, bindparam, delete, func, literal, select, text, union_all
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


def left_out(name: str) -> list[str] | None:
    """What a total leaves out, by the name a gateway has for it: ``*``, or ``*["glm-vision"]``. None is a model."""
    if name == ALL_MODELS:
        return []
    try:
        models = json.loads(name.removeprefix(ALL_MODELS)) if name.startswith(ALL_MODELS) else None
    except ValueError:
        return None
    return models if isinstance(models, list) and all(isinstance(model, str) for model in models) else None


def in_total(spent: Mapping[str, int], without: Collection[str] = ()) -> int:
    """What counts in the total of all models but ``without``. Every such sum is made here."""
    return sum(nanos for model, nanos in spent.items() if model not in without)


def dollars(nanos: int | None) -> float | None:
    return None if nanos is None else nanos / DOLLAR


async def raises(db: AsyncSession, team_id: str | None = None, user_id: str | None = None) -> dict[Subject, int]:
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
    if user_id is not None:
        where.append(Boost.user_id == user_id)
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


async def people_over(
    db: AsyncSession, window: Window, least: dict[str, int], own: dict[tuple[str, str], int]
) -> dict[tuple[str, str], int]:
    """Who spent how much on a model with their personal keys, where that is enough to matter.

    That is ``least`` for the model, or what ``own`` says for the person and the model. Only those rows come here,
    or a list of who is nearly out would read what everybody spent.
    """
    table, in_window = _rows_of(window)
    spent, personal = func.sum(table.nanos), [*in_window, table.team_id == ""]
    single = {model: nanos for model, nanos in least.items() if model != ALL_MODELS}
    questions = []
    if ALL_MODELS in least:
        of_all = select(table.user_id, literal(ALL_MODELS), spent).where(*personal)
        questions.append(of_all.group_by(table.user_id).having(spent >= least[ALL_MODELS]))
    if single:
        asked = _rows_from("asked", model=single, nanos=single.values())
        of_one = select(table.user_id, table.model, spent).join(asked, asked.c.model == table.model).where(*personal)
        questions.append(of_one.group_by(table.user_id, table.model, asked.c.nanos).having(spent >= asked.c.nanos))
    if own:
        people, models = zip(*own, strict=True)
        theirs = _rows_from("theirs", person=people, model=models, nanos=own.values())
        counts = theirs.c.model.in_([ALL_MODELS, table.model])
        of_own = select(table.user_id, theirs.c.model, spent).join(
            theirs, and_(theirs.c.person == table.user_id, counts)
        )
        by = table.user_id, theirs.c.model, theirs.c.nanos
        questions.append(of_own.where(*personal).group_by(*by).having(spent >= theirs.c.nanos))
    if not questions:
        return {}
    return {(user_id, model): int(nanos) for user_id, model, nanos in await db.execute(union_all(*questions))}


async def people_spent(
    db: AsyncSession, window: Window, models: Mapping[str, Iterable[str]]
) -> dict[tuple[str, str], int]:
    """What these people spent on these models with their personal keys. ``models`` are by person."""
    table, in_window = _rows_of(window)
    people, names = zip(*((user_id, model) for user_id, of in models.items() for model in of), strict=True)
    asked = _rows_from("asked", person=people, model=names)
    theirs = and_(asked.c.person == table.user_id, asked.c.model == table.model)
    by = table.user_id, table.model
    rows = select(*by, func.sum(table.nanos)).join(asked, theirs).where(*in_window, table.team_id == "").group_by(*by)
    return {(user_id, model): int(nanos) for user_id, model, nanos in await db.execute(rows)}


def _rows_from(name: str, **columns: Iterable) -> Any:
    """Lists as the columns of a table, however long they are. ``nanos`` are numbers, the others texts."""
    kinds = {"nanos": BigInteger}
    lists = [bindparam(None, list(x), ARRAY(kinds.get(c, String)), unique=True) for c, x in columns.items()]
    return func.unnest(*lists).table_valued(*columns).render_derived(name=name)


def _are_members(table, teams: list[str], users: list[str]) -> list:
    """That a row is of one of these teams and of the user beside it.

    Two lists of names would have PostgreSQL look for every user in every team, on every day.
    """
    asked = _rows_from("asked", team=teams, person=users)
    return [table.team_id == asked.c.team, table.user_id == asked.c.person]

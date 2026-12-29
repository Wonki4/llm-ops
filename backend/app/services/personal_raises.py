"""More budget for one person until the period ends that they are in.

A raise is an amount beside the rules. It lies over whatever applies to the person, so nothing has to be put back
when it is over: what applies then counts, also when it became another one meanwhile.
"""

from collections.abc import Iterable
from datetime import datetime
from typing import NamedTuple

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.custom_personal_budget import CustomPersonalBudgetRaise as Row
from app.services.budget_periods import Window


class Raise(NamedTuple):
    nanos: int
    period: str  # of the budget it was given for
    ends_at: datetime
    outside_total = False  # it says nothing of that, what it lies over does

    def lifts(self, nanos: int | None, of_time: Window) -> bool:
        """Whether it counts instead of a budget. Nobody gets a budget through it, and a larger one stays.

        It is for one period. When the budget is for another one by now, the amount says nothing about it,
        also on the last day of a month, which ends together with the month.
        """
        is_same_time = (of_time.period, of_time.end) == (self.period, self.ends_at)
        return is_same_time and nanos is not None and nanos < self.nanos


async def raises_of(
    db: AsyncSession, at: datetime, user_ids: Iterable[str] | None = None
) -> dict[tuple[str, str], Raise]:
    """Those that are not over yet, by person and model."""
    where = [Row.ends_at > at] if user_ids is None else [Row.ends_at > at, Row.user_id.in_(list(user_ids))]
    rows = await db.execute(select(Row.user_id, Row.model, Row.nanos, Row.period, Row.ends_at).where(*where))
    return {(user_id, model): Raise(*what) for user_id, model, *what in rows}


async def put_raise(db: AsyncSession, user_id: str, model: str, new: Raise, by: str) -> None:
    """The caller commits, as below."""
    values = {**new._asdict(), "updated_by": by}
    await db.execute(
        insert(Row)
        .values(user_id=user_id, model=model, **values)
        .on_conflict_do_update(index_elements=[Row.user_id, Row.model], set_=values | {"updated_at": func.now()})
    )


async def drop_raises(db: AsyncSession, user_id: str, models: Iterable[str] | None = None) -> None:
    """All of a person, or those of these models."""
    where = [Row.user_id == user_id] if models is None else [Row.user_id == user_id, Row.model.in_(list(models))]
    await db.execute(delete(Row).where(*where))

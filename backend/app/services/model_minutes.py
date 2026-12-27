"""The minutes of the models as the portal keeps them, and up to when they are in."""

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import BigInteger, cast, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.custom_model_capacity import CustomModelMinute as Row
from app.services.model_load import TARGETS, Counted

_MARKER = "model_minutes_until"


async def read_mark(db: AsyncSession) -> datetime | None:
    """Every minute before this moment is in. None as long as there is none."""
    found = await db.scalar(text("SELECT value FROM custom_portal_settings WHERE key = :key"), {"key": _MARKER})
    return datetime.fromisoformat(found) if found else None


async def collected_until(db: AsyncSession) -> datetime | None:
    """Every hour before this moment is in. A screen shows whole hours."""
    mark = await read_mark(db)
    return mark and mark.replace(minute=0, second=0, microsecond=0)


async def save_collected_until(db: AsyncSession, until: datetime) -> None:
    """The caller commits it together with the minutes."""
    await db.execute(
        text(
            "INSERT INTO custom_portal_settings (key, value) VALUES (:key, :value) "
            "ON CONFLICT (key) DO UPDATE SET value = :value, updated_at = now()"
        ),
        {"key": _MARKER, "value": until.isoformat()},
    )


async def read_minutes(
    db: AsyncSession, names: Sequence[str], start: datetime, end: datetime, target: int
) -> list[Counted]:
    """The minutes of all names together, from ``start`` on and before ``end``."""
    late = Row.late[TARGETS.index(target) + 1]  # the first of an array in PostgreSQL is number 1
    # In the order of Counted.
    counts = (
        Row.requests, Row.input_tokens, Row.output_tokens, Row.known, late, Row.unanswered,
        Row.cached_tokens, Row.failed, Row.failed_input_tokens,
    )  # fmt: skip
    rows = await db.execute(
        select(Row.minute, *(cast(func.sum(count), BigInteger) for count in counts))
        .where(Row.model.in_(names), Row.minute >= start, Row.minute < end)
        .group_by(Row.minute)
        .order_by(Row.minute)
    )
    return [Counted(*row) for row in rows]

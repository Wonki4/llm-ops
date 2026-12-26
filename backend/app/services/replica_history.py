"""How many replicas of a deployment were ready, and when.

A minute of the request log says what one replica took only together with the number of replicas in that
minute, and the cluster does not keep it. The reconciler, which reads the counts anyway, writes them down.
"""

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.custom_model_capacity import CustomDeploymentReplicas as Row
from app.services import pd_serving

# The reconciler comes by once a minute. After a longer break nobody knows what was in between.
_UNWATCHED = timedelta(minutes=5)
# A day more than the longest period that can be looked at.
_KEPT = timedelta(days=31)
_MINUTE = timedelta(minutes=1)


class Span(NamedTuple):
    start: datetime
    end: datetime
    ready: dict[str, int]


def ready_counts(dep) -> dict[str, int]:
    """The replicas of each pool that were ready when the reconciler last looked."""
    if pd_serving.is_pd(dep):
        pools = dep.pd_status or {}
        return {role: (pools.get(role) or {}).get("ready") or 0 for role in pd_serving.ROLES}
    # The row keeps its last count when the deployment is gone from the cluster.
    return {"aggregated": 0 if dep.status == "Missing" else dep.ready_replicas or 0}


async def note_replicas(db: AsyncSession, dep, now: datetime) -> None:
    ready = ready_counts(dep)
    newest = select(func.max(Row.started_at)).where(Row.deployment_id == dep.id).scalar_subquery()
    unchanged = await db.execute(
        update(Row)
        .where(Row.deployment_id == dep.id, Row.started_at == newest)
        .where(Row.ready == ready, Row.seen_at >= now - _UNWATCHED)
        # Another worker with a clock that is ahead may have been here already.
        .values(seen_at=func.greatest(Row.seen_at, now))
        .execution_options(synchronize_session=False)
    )
    if unchanged.rowcount:
        return
    await db.execute(delete(Row).where(Row.deployment_id == dep.id, Row.seen_at < now - _KEPT))
    row = {"deployment_id": dep.id, "started_at": now, "seen_at": now, "ready": ready}
    await db.execute(insert(Row).values(row).on_conflict_do_nothing())


async def read_spans(db: AsyncSession, deployment_id: UUID, start: datetime, end: datetime) -> list[Span]:
    """Everything known of the time from ``start`` to ``end``, and a little around it."""
    rows = await db.execute(
        select(Row.started_at, Row.seen_at, Row.ready)
        .where(Row.deployment_id == deployment_id, Row.seen_at >= start, Row.started_at <= end)
        .order_by(Row.started_at)
    )
    return [Span(*row) for row in rows]


async def known_since(db: AsyncSession, deployment_id: UUID) -> datetime | None:
    return await db.scalar(select(func.min(Row.started_at)).where(Row.deployment_id == deployment_id))


def sets(ready: Mapping[str, int | None], basis: Mapping[str, int]) -> float:
    """How many times the ready replicas hold ``basis``. The pool with the fewest decides, as both are needed."""
    if ready.keys() != basis.keys():
        return 0
    return min((ready[pool] or 0) / basis[pool] for pool in basis)


def units_of(spans: Iterable[Span], basis: Mapping[str, int], minutes: Sequence[datetime]) -> dict[datetime, float]:
    """The sets of ``basis`` in each of the ascending ``minutes``.

    A minute that nobody watched from beginning to end, or in which nothing was ready, is not in it.
    """
    found = {}
    for span in spans:
        if units := sets(span.ready, basis):
            watched = slice(bisect_left(minutes, span.start), bisect_right(minutes, span.end - _MINUTE))
            found.update(dict.fromkeys(minutes[watched], units))
    return found

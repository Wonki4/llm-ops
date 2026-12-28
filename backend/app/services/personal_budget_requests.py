"""People ask for a larger budget of their personal keys, over all models, and a super user answers.

What is approved becomes just what a super user would set by hand: more until the period ends, or a value of their
own. Requests of team members are elsewhere (``api/team_requests``), as other systems answer those.
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import ColumnElement, String, and_, any_, case, func, literal, or_, select, text, update
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.litellm import LiteLLMClient
from app.db.models.custom_personal_budget import APPROVED, CANCELLED, EXPIRED, PENDING, REJECTED
from app.db.models.custom_personal_budget import CustomPersonalBudgetRequest as Request
from app.jobs.apply_cost_schedule import schedule_tz
from app.services.group_members import people_called
from app.services.model_budgets import ALL_MODELS, DOLLAR, Subject, dollars
from app.services.own_limits import known_people
from app.services.people_budgets import people_rows
from app.services.personal_raises import raises_of
from app.services.subject_limits import Change, applied_budget, raise_budgets, save_rows, window_of

ENABLED_KEY, MAX_KEY = "personal_budget_requests_enabled", "personal_budget_request_max"
_SHOWN, _PAST = 50, 5  # requests of one person: in their list, and beside another one


def _now() -> datetime:
    return datetime.now(UTC)


def is_enabled(value: str | None) -> bool:
    """From the first day on, unless a super user turned it off."""
    return value != "false"


def the_most(value: str | None) -> float | None:
    return float(value) if value else None


async def _settings(db: AsyncSession) -> tuple[bool, float | None]:
    keys = {"keys": [ENABLED_KEY, MAX_KEY]}
    rows = await db.execute(text("SELECT key, value FROM custom_portal_settings WHERE key = ANY(:keys)"), keys)
    values = {row.key: row.value for row in rows}
    return is_enabled(values.get(ENABLED_KEY)), the_most(values.get(MAX_KEY))


# ─── A period that is over ────────────────────────────────────


def _status(request: Request, at: datetime) -> str:
    """Nothing closes a request when its period ends. Whoever looks at it sees that it is over."""
    is_over = request.status == PENDING and request.ends_at is not None and request.ends_at <= at
    return EXPIRED if is_over else request.status


def _waits(at: datetime) -> ColumnElement[bool]:
    return and_(Request.status == PENDING, or_(Request.ends_at.is_(None), Request.ends_at > at))


def _has(status: str, at: datetime) -> ColumnElement[bool]:
    if status == PENDING:
        return _waits(at)
    if status == EXPIRED:
        return or_(Request.status == EXPIRED, and_(Request.status == PENDING, Request.ends_at <= at))
    return Request.status == status


def _shown(request: Request, at: datetime) -> dict:
    approved = {"budget": dollars(request.approved_nanos), "once": request.approved_once}
    return {
        "id": str(request.id),
        "user_id": request.user_id,
        "budget": dollars(request.nanos),
        "period": request.period,
        "once": request.once,
        "ends_at": request.ends_at and request.ends_at.astimezone(schedule_tz()).isoformat(),
        "message": request.message,
        "status": _status(request, at),
        "approved": approved if request.status == APPROVED else None,
        "reviewed_by": request.reviewed_by,
        "comment": request.comment,
        "created_at": request.created_at.isoformat(),
        "reviewed_at": request.reviewed_at and request.reviewed_at.isoformat(),
    }


# ─── For the person ───────────────────────────────────────────


async def ask(
    db: AsyncSession, litellm_db: AsyncSession, user_id: str, amount: Decimal, *, once: bool, message: str
) -> dict:
    """Whether the person has personal keys is checked before."""
    enabled, most = await _settings(db)
    if not enabled:
        raise HTTPException(status_code=403, detail="Requests for a larger personal budget are turned off")
    if most is not None and amount > Decimal(str(most)):
        raise HTTPException(status_code=422, detail=f"You can ask for ${most:,.2f} at most")
    at, nanos = _now(), int(amount * DOLLAR)
    applied = await applied_budget(db, litellm_db, user_id)
    if applied is None or applied.nanos is None:
        raise HTTPException(status_code=409, detail="You have no budget over all models that could be raised")
    of_time, has = window_of(applied, at), applied.nanos
    raised = (await raises_of(db, at, [user_id])).get((user_id, ALL_MODELS))
    if once and raised and raised.lifts(has, of_time):
        has = raised.nanos
    if nanos <= has:
        detail = f"The budget for all models is ${dollars(has):,.2f} already. Ask for more."
        raise HTTPException(status_code=422, detail=detail)
    over = Request.user_id == user_id, _has(EXPIRED, at), Request.status == PENDING
    await db.execute(update(Request).where(*over).values(status=EXPIRED))
    ends_at = of_time.end if once else None
    values = {"nanos": nanos, "period": applied.period, "once": once, "ends_at": ends_at, "message": message}
    # The index lets one wait, also when the button is pressed twice at once.
    new = await db.scalar(
        insert(Request)
        .values(id=uuid.uuid4(), user_id=user_id, status=PENDING, created_at=at, **values)
        .on_conflict_do_nothing(index_elements=[Request.user_id], index_where=text(f"status = '{PENDING}'"))
        .returning(Request)
    )
    if new is None:
        raise HTTPException(status_code=409, detail="You already have a request that is waiting")
    await db.commit()
    return _shown(new, at)


async def _of_person(db: AsyncSession, user_id: str, most: int, *where: ColumnElement[bool]) -> list[dict]:
    newest_first = select(Request).where(Request.user_id == user_id, *where).order_by(Request.created_at.desc())
    return [_shown(request, _now()) for request in await db.scalars(newest_first.limit(most))]


async def of_person(db: AsyncSession, user_id: str) -> dict:
    enabled, most = await _settings(db)
    return {"enabled": enabled, "max_budget": most, "requests": await _of_person(db, user_id, _SHOWN)}


async def _to_answer(db: AsyncSession, request_id: uuid.UUID, at: datetime, **of: str) -> Request:
    """One that waits. Nobody else answers it until this transaction ends."""
    locked = select(Request).filter_by(id=request_id, **of).with_for_update()
    request = await db.scalar(locked.execution_options(populate_existing=True))
    if request is None:
        raise HTTPException(status_code=404, detail="Request not found")
    if (status := _status(request, at)) != PENDING:
        raise HTTPException(status_code=400, detail=f"Request already {status}")
    return request


async def cancel(db: AsyncSession, request_id: uuid.UUID, user_id: str) -> dict:
    request = await _to_answer(db, request_id, at := _now(), user_id=user_id)
    request.status = CANCELLED
    await db.commit()
    return _shown(request, at)


# ─── For a super user ─────────────────────────────────────────


async def page_of(
    db: AsyncSession, litellm_db: AsyncSession, status: str | None, search: str, page: int, page_size: int
) -> dict:
    """Those that wait come first, the oldest first. Then the answered ones, the newest first."""
    at, waits = _now(), _waits(_now())
    where = [] if status is None else [_has(status, at)]
    if search:
        found = func.strpos(func.lower(Request.user_id), search.lower()) > 0
        called = literal(await people_called(db, search), ARRAY(String))  # one value, however many they are
        where.append(or_(found, Request.user_id == any_(called)))
    order = waits.desc(), case((waits, Request.created_at)), Request.created_at.desc(), Request.id
    in_page = select(Request).where(*where).order_by(*order).limit(page_size).offset((page - 1) * page_size)
    requests = list(await db.scalars(in_page))
    count = select(func.count()).select_from(Request)
    items = [_shown(request, at) for request in requests]
    known = await known_people(db, {item["user_id"] for item in items})
    people = await people_rows(db, litellm_db, {item["user_id"] for item in items if item["status"] == PENDING}, at)
    for item in items:
        row = people.get(item["user_id"]) if item["status"] == PENDING else None
        person = known.get(item["user_id"])
        item["name"], item["has_page"] = person or (None, False)
        item["now"] = row and row["total"]
        item["blocked_by"] = row and row["also_used_up"]
    return {
        "total": await db.scalar(count.where(*where)),
        "waiting": await db.scalar(count.where(waits)),
        "items": items,
    }


async def before(db: AsyncSession, request_id: uuid.UUID) -> list[dict]:
    """What the same person asked for before."""
    request = await db.get(Request, request_id)
    if request is None:
        raise HTTPException(status_code=404, detail="Request not found")
    return await _of_person(db, request.user_id, _PAST, Request.id != request_id)


def _answer(request: Request, status: str, by: str, comment: str | None, at: datetime) -> None:
    request.status, request.reviewed_by, request.reviewed_at = status, by, at
    request.comment = comment


async def approve(
    db: AsyncSession,
    litellm_db: AsyncSession,
    litellm: LiteLLMClient,
    request_id: uuid.UUID,
    by: str,
    *,
    amount: Decimal | None = None,
    once: bool | None = None,
    comment: str | None = None,
) -> dict:
    """As asked for, or with another amount or time. The answer and the budget are saved together or not at all."""
    request = await _to_answer(db, request_id, at := _now())
    user_id = request.user_id
    if not (await people_rows(db, litellm_db, [user_id], at))[user_id]["access"]:
        raise HTTPException(status_code=409, detail="This person has no access to personal keys any more")
    amount = Decimal(request.nanos) / DOLLAR if amount is None else amount
    once = request.once if once is None else once
    applied = await applied_budget(db, litellm_db, user_id)
    if applied is None or applied.nanos is None:
        raise HTTPException(status_code=409, detail="There is no budget to raise for all models")
    if applied.period != request.period:
        changed = f"The period of the budget was changed from {request.period} to {applied.period}"
        detail = f"{changed} after this was asked for. Reject it, so that the person can ask again."
        raise HTTPException(status_code=409, detail=detail)
    raised = (await raises_of(db, at, [user_id])).get((user_id, ALL_MODELS))
    lasting = raised.nanos if raised and raised.lifts(applied.nanos, window_of(applied, at)) else 0
    has, nanos = max(applied.nanos, lasting if once else 0), int(amount * DOLLAR)
    if nanos <= has:
        detail = f"The budget for all models is ${dollars(has):,.2f} already. A raise must be more."
        raise HTTPException(status_code=422, detail=detail)
    _answer(request, APPROVED, by, comment, at)
    request.approved_nanos, request.approved_once = nanos, once
    await db.flush()
    if once:
        await raise_budgets(db, litellm_db, user_id, {ALL_MODELS: amount}, by)
        await db.commit()
    else:
        for_good = [Change(model=ALL_MODELS, budget=amount)]
        person = Subject("user", user_id=user_id)
        await save_rows(db, litellm_db, litellm, person, for_good, by, keeps_raise=lasting > nanos)
    return _shown(request, at)


async def reject(db: AsyncSession, request_id: uuid.UUID, by: str, comment: str | None = None) -> dict:
    request = await _to_answer(db, request_id, at := _now())
    _answer(request, REJECTED, by, comment, at)
    await db.commit()
    return _shown(request, at)

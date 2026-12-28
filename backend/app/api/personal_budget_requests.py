"""Requests of people for a larger budget of their personal keys."""

import uuid
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.keys import require_personal_access
from app.auth.deps import get_current_user, require_super_user
from app.clients.litellm import LiteLLMClient, get_litellm_client
from app.db.models.custom_user import CustomUser
from app.db.session import get_db, get_litellm_db
from app.services import personal_budget_requests as requests
from app.services.litellm_totals import NO_BUDGET

router = APIRouter(prefix="/api/personal-budget-requests", tags=["personal-budget-requests"])

Amount = Annotated[Decimal, Field(gt=0, lt=NO_BUDGET, decimal_places=2)]
_Text = StringConstraints(strip_whitespace=True, max_length=2000)
Message = Annotated[str, _Text, Field(min_length=1)]
Comment = Annotated[str, _Text]


class Asked(BaseModel):
    budget: Amount
    once: bool = True
    message: Message


class Rejected(BaseModel):
    comment: Comment | None = None


class Approved(Rejected):
    """What is not sent stays as the person asked for it."""

    budget: Amount | None = None
    once: bool | None = None


def _id_in_litellm(user: CustomUser) -> str:
    return user.litellm_user_id or user.user_id


@router.post("", status_code=status.HTTP_201_CREATED)
async def ask(
    body: Asked,
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    user_id = _id_in_litellm(user)
    await require_personal_access(db, litellm_db, user_id)
    return await requests.ask(db, litellm_db, user_id, body.budget, once=body.once, message=body.message)


@router.get("/mine")
async def list_mine(user: CustomUser = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    """The user's requests, and whether and up to what amount they can send one."""
    return await requests.of_person(db, _id_in_litellm(user))


@router.delete("/{request_id}")
async def cancel(
    request_id: uuid.UUID, user: CustomUser = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> dict:
    return await requests.cancel(db, request_id, _id_in_litellm(user))


@router.get("")
async def list_all(
    status: Literal["pending", "approved", "rejected", "cancelled", "expired"] | None = None,
    search: str = Query("", max_length=128),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    _: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    return await requests.page_of(db, litellm_db, status, search.strip(), page, page_size)


@router.get("/{request_id}/history")
async def history(
    request_id: uuid.UUID, _: CustomUser = Depends(require_super_user), db: AsyncSession = Depends(get_db)
) -> dict:
    """What the same person asked for before."""
    return {"requests": await requests.before(db, request_id)}


@router.post("/{request_id}/approve")
async def approve(
    request_id: uuid.UUID,
    body: Approved = Approved(),
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    other = {"amount": body.budget, "once": body.once, "comment": body.comment}
    return await requests.approve(db, litellm_db, litellm, request_id, user.user_id, **other)


@router.post("/{request_id}/reject")
async def reject(
    request_id: uuid.UUID,
    body: Rejected = Rejected(),
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    return await requests.reject(db, request_id, user.user_id, body.comment)

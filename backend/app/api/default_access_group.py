"""The access group everybody gets (Super User only): what anyone may call with a personal key.

It is given at the first login, and once to the people there are when an admin asks for it. Nobody gets it
back who was taken out of it later.
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import access_groups
from app.auth.deps import require_super_user
from app.clients.litellm import LiteLLMClient, get_litellm_client
from app.db.models.custom_user import CustomUser
from app.db.session import get_db, get_litellm_db
from app.services.access_group_settings import group_order, save_default
from app.services.group_members import count_everyone, give_everyone

router = APIRouter(prefix="/api/admin/default-access-group", tags=["access-groups"])


async def _check(db: AsyncSession, litellm: LiteLLMClient, group: str) -> None:
    if not await access_groups._models_of(db, await access_groups._catalog(litellm), group):
        raise HTTPException(status_code=400, detail=f"access group {group!r} has no models; add one first")


@router.get("")
async def read_default_group(
    _admin: CustomUser = Depends(require_super_user), db: AsyncSession = Depends(get_db)
) -> dict:
    return {"group": (await group_order(db)).default}


@router.get("/preview")
async def preview_default_group(
    group: str,
    _admin: CustomUser = Depends(require_super_user),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """How many of the people there are would get the group now, and how many are left as they are."""
    await _check(db, litellm, group)
    return (await count_everyone(litellm_db, group))._asdict()


class DefaultGroup(BaseModel):
    group: str | None  # None: nobody gets anything
    give_now: bool = False  # to the people there are, too


@router.put("")
async def save_default_group(
    body: DefaultGroup,
    admin: CustomUser = Depends(require_super_user),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """The group given before stays with those who have it."""
    if body.group is not None:
        await _check(db, litellm, body.group)
    await save_default(db, body.group, admin.user_id)
    await db.commit()  # first: who signs in while the others are given it gets it too
    given = await give_everyone(litellm_db, body.group) if body.group is not None and body.give_now else 0
    return {"group": body.group, "given": given}

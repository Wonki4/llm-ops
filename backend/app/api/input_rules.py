"""Which model answers a call to another one, by what its input is. Super admins set it, the gateway follows it."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import require_super_user
from app.clients.litellm import LiteLLMClient, get_litellm_client
from app.db.models.custom_input_rule import CustomInputRule as Rule
from app.db.models.custom_user import CustomUser
from app.db.session import get_db, get_litellm_db
from app.services.input_rules import (
    cautions,
    models_of,
    models_with_a_rule,
    most_input,
    rule_of,
    rules_that_call,
    some_server_counts,
    what_is_wrong,
    where_to_count,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin/input-rules", tags=["input-rules"])

Name = Annotated[str, Field(min_length=1, max_length=256)]
Called = Annotated[Name, Query()]


class Step(BaseModel):
    up_to: Annotated[int, Field(strict=True, ge=1, lt=10**9)] | None  # tokens. None: all that is longer
    model: Name


class Steps(BaseModel):
    text: list[Step]
    media: list[Step] | None = None
    count_on_server: bool = False  # the server of the called model says how long an input is


class Saved(Steps):
    seen: str | None = None  # ``updated_at`` of the rule that was changed, None where there was none. Left out: any


async def _served(litellm: LiteLLMClient) -> list[dict] | None:
    try:
        return await litellm.get_model_info()
    except Exception as exc:
        logger.warning("LiteLLM did not list its models: %s", type(exc).__name__)
        return None


async def _checked(model: str, body: Steps, litellm: LiteLLMClient) -> tuple[dict, list[dict]]:
    """The rule as it is saved, and what LiteLLM serves."""
    served = await _served(litellm)
    if served is None:
        raise HTTPException(502, "LiteLLM did not say which models it has. Try again later")
    rule = body.model_dump(include=set(Steps.model_fields))
    if wrong := what_is_wrong(model, rule["text"], rule["media"], models_of(served)):
        raise HTTPException(400, wrong)
    return rule, served


async def _shown(db: AsyncSession, litellm_db: AsyncSession, model: str, served: list[dict] | None) -> dict:
    rule = await rule_of(db, model)
    return {
        "rule": rule
        and {
            "text": rule.text_steps,
            "media": rule.media_steps,
            "count_on_server": rule.count_on_server,
            "updated_by": rule.updated_by,
            "updated_at": rule.updated_at.isoformat(),
        },
        "called_by": await rules_that_call(db, model),
        "models": None if served is None else models_of(served),
        "max_input": most_input(served or []),
        "cautions": await cautions(litellm_db, model, rule.text_steps, rule.media_steps, served, rule.count_on_server)
        if rule and served is not None
        else [],
    }


@router.get("")
async def read(
    model: Called,
    _admin: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    return await _shown(db, litellm_db, model, await _served(litellm))


@router.get("/models")
async def with_a_rule(_admin: CustomUser = Depends(require_super_user), db: AsyncSession = Depends(get_db)) -> dict:
    """For the list of models. LiteLLM is not asked."""
    return {"models": await models_with_a_rule(db)}


@router.post("/check")
async def check(
    model: Called,
    body: Steps,
    _admin: CustomUser = Depends(require_super_user),
    litellm_db: AsyncSession = Depends(get_litellm_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    """What to mind about a rule before it is saved. Only now the model server is asked whether it counts."""
    rule, served = await _checked(model, body, litellm)
    found = await cautions(litellm_db, model, **rule, served=served)
    places = where_to_count(model, served) if body.count_on_server else []
    if places and not await some_server_counts(places):
        found.append({"kind": "not_counted", "model": model})
    return {"cautions": found}


@router.put("")
async def save(
    model: Called,
    body: Saved,
    admin: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    rule, served = await _checked(model, body, litellm)
    if "seen" in body.model_fields_set:
        now = await rule_of(db, model)
        if body.seen != (now and now.updated_at.isoformat()):
            raise HTTPException(
                409,
                f"{now.updated_by or 'Somebody'} has saved another rule meanwhile. Look at it before you save yours"
                if now
                else "Somebody has removed this rule meanwhile",
            )
    values = {"text_steps": rule["text"], "media_steps": rule["media"], "count_on_server": rule["count_on_server"]}
    values["updated_by"] = admin.user_id
    values["updated_at"] = func.clock_timestamp()
    await db.execute(
        insert(Rule).values(model=model, **values).on_conflict_do_update(index_elements=[Rule.model], set_=values)
    )
    await db.commit()
    return await _shown(db, litellm_db, model, served)


@router.delete("")
async def remove(
    model: Called,
    _admin: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    await db.execute(delete(Rule).where(Rule.model == model))
    await db.commit()
    return await _shown(db, litellm_db, model, await _served(litellm))

"""A person's decision to register a portal deployment in LiteLLM, and to undo it.

``litellm_wanted`` records the decision; the reconciler registers a wanted row
once it is Ready. These functions are the one way to ask for a registration,
change its call name, register again and unregister. The routes below and the
team operator routes call them.

The POST and DELETE routes hold the deployment's row lock from the load until
the request ends, the same lock the reconciler takes before it registers. So
the two functions that change the registration make no database query beyond
what they need.
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.model_deployments import _deployment_or_404, _litellm_name, _serialize, require_validation_editable
from app.auth.deps import require_super_user
from app.clients.litellm import LiteLLMClient, get_litellm_client
from app.db.models.custom_model_deployment import CustomModelDeployment
from app.db.models.custom_user import CustomUser
from app.db.session import get_db
from app.jobs import reconcile_deployments
from app.services import aggregated_router
from app.services.litellm_registration import (
    PricesPerMillion,
    keep_entry_values,
    litellm_name,
    prices_per_million,
    registration_preview,
    registration_prices,
    registration_state,
    remove_entry,
)

router = APIRouter(prefix="/api/model-deployments", tags=["model-deployments"])


class RegistrationRequest(BaseModel):
    litellm_model_name: str | None = None  # blank = the deployment's own name
    prices_per_million_tokens: PricesPerMillion | None = None  # left out = the saved ones, null = none

    @field_validator("litellm_model_name")
    @classmethod
    def _name(cls, v: str | None) -> str | None:
        return _litellm_name(v)


async def registration_target(db: AsyncSession, dep: CustomModelDeployment) -> tuple[bool, str | None, str | None]:
    """``(ready, api_base, reason)``: whether the deployment can be registered now, the router
    URL to register it under (None: its own ingress), and why not when it cannot."""
    if dep.status != "Ready":
        return False, None, f"Deployment is {dep.status}; only a Ready deployment can be registered"
    if aggregated_router.routed(dep):
        api_base, reason = await reconcile_deployments._router_target(db, dep)
        if api_base is None:
            return False, None, f"Router not ready: {reason}"
        return True, api_base, None
    return True, None, None


async def _keep_entry_values(litellm: LiteLLMClient, dep: CustomModelDeployment) -> None:
    try:
        await keep_entry_values(litellm, dep)
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Could not read the LiteLLM entry; nothing was changed") from exc


async def register_deployment(
    db: AsyncSession,
    litellm: LiteLLMClient,
    dep: CustomModelDeployment,
    user: CustomUser,
    *,
    name: str | None = None,
    set_name: bool = False,
    prices: PricesPerMillion | None = None,
    set_prices: bool = False,
) -> str | None:
    """Ask for a registration, and make it when the deployment can take it now.

    Returns why the registration is waiting, or None once it is made. With an
    entry already there it registers again: the new entry is made first, with the
    prices and the access groups of the old one, and the old one removed only
    after that worked.
    """
    require_validation_editable(dep)
    ready, api_base, reason = await registration_target(db, dep)
    has_entry = bool(dep.litellm_model_id)
    if has_entry and not ready:
        raise HTTPException(status_code=409, detail=reason)

    if has_entry:
        await _keep_entry_values(litellm, dep)
    if set_prices:  # over the saved ones: LiteLLM has more kinds of prices than people are asked for
        dep.litellm_prices = {**(dep.litellm_prices or {}), **prices.per_token()} if prices else None
    previous_name = dep.litellm_model_name
    if set_name:
        dep.litellm_model_name = name

    if not has_entry and not ready:
        dep.litellm_wanted = True
        dep.updated_by = user.user_id
        await db.flush()
        return reason

    if not has_entry:
        # The reconciler's deterministic id: a repeated press adopts the entry already made.
        model_id = await reconcile_deployments._register_with_litellm(litellm, dep, api_base=api_base, idempotent=True)
        if not model_id:
            dep.litellm_model_name = previous_name
            raise HTTPException(status_code=502, detail="LiteLLM /model/new failed; check logs")
    else:
        # A fresh id: with unchanged values the deterministic id would be the old entry's.
        model_id = await reconcile_deployments._register_with_litellm(litellm, dep, api_base=api_base)
        if not model_id:
            dep.litellm_model_name = previous_name
            raise HTTPException(status_code=502, detail="LiteLLM /model/new failed; check logs")
        if not await remove_entry(litellm, dep.litellm_model_id):
            new_removed = await remove_entry(litellm, str(model_id))
            dep.litellm_model_name = previous_name
            detail = "Could not remove the previous LiteLLM entry; nothing was changed"
            if not new_removed:
                detail += (
                    f" The new entry {model_id} could not be removed either;"
                    " delete it from the model's connections tab."
                )
            raise HTTPException(status_code=502, detail=detail)

    dep.litellm_model_id = str(model_id)
    dep.litellm_wanted = True
    dep.updated_by = user.user_id
    await reconcile_deployments._ensure_catalog(db, litellm_name(dep), user.user_id)
    verb = "Re-registered" if has_entry else "Registered"
    await reconcile_deployments._record_event(
        db, dep, "LitellmRegistered", "info", None, None, f"{verb} as LiteLLM model id={model_id} by {user.user_id}"
    )
    await db.flush()
    return None


async def unregister_deployment(
    db: AsyncSession, litellm: LiteLLMClient, dep: CustomModelDeployment, user: CustomUser
) -> None:
    """Take the deployment out of LiteLLM, or cancel a request that was not made yet.

    The prices and the access groups of the entry stay on the row for a later registration.
    The deployment's status is not looked at: a Missing deployment can still be
    unregistered. When LiteLLM keeps the entry nothing is changed.
    """
    require_validation_editable(dep)
    if registration_state(dep) == "none":
        return
    old_id = dep.litellm_model_id
    if old_id:
        await _keep_entry_values(litellm, dep)
    if old_id and not await remove_entry(litellm, old_id):
        raise HTTPException(status_code=502, detail="Could not remove the LiteLLM entry; nothing was changed")
    dep.litellm_model_id = None
    dep.litellm_wanted = False
    dep.updated_by = user.user_id
    message = (
        f"Unregistered from LiteLLM (id={old_id}) by {user.user_id}"
        if old_id
        else f"Registration request cancelled by {user.user_id}"
    )
    await reconcile_deployments._record_event(db, dep, "LitellmUnregistered", "info", None, None, message)
    await db.flush()


async def registration_status(
    db: AsyncSession, litellm: LiteLLMClient, dep: CustomModelDeployment, name: str | None
) -> dict:
    """What a registration would do now, for the card that asks for it."""
    suggested = litellm_name(dep)
    model_name = (name or "").strip() or suggested
    ready, api_base, reason = await registration_target(db, dep)
    routed_waiting = aggregated_router.routed(dep) and api_base is None
    try:
        preview = registration_preview(dep, api_base)
        litellm_model, shown_base = preview["litellm_model"], None if routed_waiting else preview["api_base"]
    except Exception:
        litellm_model = shown_base = None  # a row that no longer renders
    try:
        own_id = dep.litellm_model_id
        same_name = sum(
            1
            for row in await litellm.get_model_info()
            if row.get("model_name") == model_name and (row.get("model_info") or {}).get("id") != own_id
        )
    except Exception:
        same_name = None
    return {
        "state": registration_state(dep),
        "suggested_name": suggested,
        "model_name": model_name,
        "litellm_model": litellm_model,
        "api_base": shown_base,
        "ready": ready,
        "reason": reason,
        "same_name_connections": same_name,
        "saved_prices_per_million_tokens": prices_per_million(registration_prices(dep)),
        "saved_access_groups": dep.litellm_access_groups or [],
    }


@router.get("/{deployment_id}/litellm-registration")
async def get_registration(
    deployment_id: str,
    name: str | None = None,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    dep = await _deployment_or_404(db, deployment_id)
    require_validation_editable(dep)
    return await registration_status(db, litellm, dep, name)


@router.post("/{deployment_id}/litellm-registration")
async def register(
    deployment_id: str,
    body: RegistrationRequest | None = None,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    """Ask for the registration; make it when the deployment is Ready, else when it turns Ready."""
    dep = await _deployment_or_404(db, deployment_id, for_update=True)
    body = body or RegistrationRequest()
    reason = await register_deployment(
        db,
        litellm,
        dep,
        user,
        name=body.litellm_model_name,
        set_name="litellm_model_name" in body.model_fields_set,
        prices=body.prices_per_million_tokens,
        set_prices="prices_per_million_tokens" in body.model_fields_set,
    )
    return {**_serialize(dep), "registration_reason": reason}


@router.delete("/{deployment_id}/litellm-registration")
async def unregister(
    deployment_id: str,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    dep = await _deployment_or_404(db, deployment_id, for_update=True)
    await unregister_deployment(db, litellm, dep, user)
    return _serialize(dep)

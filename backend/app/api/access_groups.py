"""Model access groups (Super User only): the groups in ``model_info.access_groups`` and
the users whose personal-key grant (``LiteLLM_UserTable.models``) names them.

Groups are edited through LiteLLM's ``/access_group/*`` API, which only touches DB
models; a group a config.yaml model carries keeps that membership (shown locked).
A user is a member when the group's name is in their grant — the same list the
per-user personal-access editor writes, so both screens stay in step.
Budgets and limits of a group are in ``subject_limits``.
"""

import logging
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import require_super_user
from app.clients.litellm import LiteLLMClient, get_litellm_client
from app.db.models.custom_user import CustomUser
from app.db.session import get_db, get_litellm_db
from app.services.access_group_settings import (
    forget_group,
    forget_group_for_later,
    group_order,
    groups_kept_here,
    groups_with_values,
    save_order,
)
from app.services.group_members import add, add_ahead, page_of, remove
from app.services.personal_access import (
    ALL_PROXY_MODELS,
    grant_state,
    has_grant,
    normalize_user_id,
    remove_grant_entry,
    validate_group_name,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin/access-groups", tags=["access-groups"])
order_router = APIRouter(tags=["access-groups"])  # below the prefix its path would be the name of a group

Search = Annotated[str, Query(max_length=128)]
Page = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=100)]


# ─── what /model/info says ──────────────────────────────────────────────────


class _Catalog:
    """Groups and models from LiteLLM ``/model/info`` (one row per deployment)."""

    def __init__(self, rows: list[dict]):
        self.models: dict[str, dict] = {}  # name → {editable: has a DB deployment, access_groups}
        self.groups: dict[str, dict[str, bool]] = {}  # group → {model name: locked}
        self.on_db: set[str] = set()  # groups some DB deployment carries (all LiteLLM's API sees)
        for row in rows or []:
            name = row.get("model_name")
            if not name:
                continue
            info = row.get("model_info") or {}
            is_db = info.get("db_model") is True
            groups = [str(g) for g in info.get("access_groups") or [] if g]
            model = self.models.setdefault(name, {"editable": False, "access_groups": []})
            model["editable"] = model["editable"] or is_db
            for g in groups:
                if g not in model["access_groups"]:
                    model["access_groups"].append(g)
                members = self.groups.setdefault(g, {})
                # locked: a config deployment of this model carries the group (LiteLLM won't untag it)
                members[name] = members.get(name, False) or not is_db
                if is_db:
                    self.on_db.add(g)

    def members(self, group: str) -> dict[str, bool]:
        if group not in self.groups:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"access group {group!r} not found")
        return self.groups[group]

    def locked(self, group: str) -> bool:
        return any(self.groups.get(group, {}).values())


async def _catalog(litellm: LiteLLMClient) -> _Catalog:
    return _Catalog(await litellm.get_model_info())


async def _in_order(db: AsyncSession, catalog: _Catalog) -> list[str]:
    """Every group: LiteLLM's, and those it lost with their last model."""
    return (await group_order(db)).sort({*catalog.groups, *await groups_kept_here(db)})


async def _models_of(db: AsyncSession, catalog: _Catalog, group: str) -> dict[str, bool]:
    if group not in catalog.groups and group in await groups_kept_here(db):
        return {}
    return catalog.members(group)


def _litellm_error(e: httpx.HTTPStatusError) -> HTTPException:
    try:
        detail = e.response.json().get("detail")
        detail = detail.get("error", detail) if isinstance(detail, dict) else detail
    except ValueError:
        detail = e.response.text
    return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"LiteLLM: {detail}")


def _editable_names(catalog: _Catalog, names: list[str]) -> list[str]:
    """``names`` deduplicated; 400 for a name LiteLLM cannot tag (unknown or config-only)."""
    out = list(dict.fromkeys(n.strip() for n in names if n and n.strip()))
    unknown = [n for n in out if n not in catalog.models]
    if unknown:
        raise HTTPException(status_code=400, detail=f"unknown models: {', '.join(unknown)}")
    config_only = [n for n in out if not catalog.models[n]["editable"]]
    if config_only:
        raise HTTPException(
            status_code=400,
            detail=f"config.yaml models cannot be added or removed here: {', '.join(config_only)}",
        )
    return out


# ─── users ──────────────────────────────────────────────────────────────────


async def _fetch(session: AsyncSession, sql: str, params: dict | None = None) -> list[dict]:
    result = await session.execute(text(sql), params or {})
    return [dict(r) for r in result.mappings()]


async def _portal_users(db: AsyncSession, ids: list[str]) -> dict[str, dict]:
    if not ids:
        return {}
    rows = await _fetch(
        db, "SELECT user_id, display_name, email FROM custom_users WHERE user_id = ANY(:ids)", {"ids": ids}
    )
    return {r["user_id"]: r for r in rows}


async def _grants(litellm_db: AsyncSession, ids: list[str]) -> dict[str, list[str]]:
    if not ids:
        return {}
    rows = await _fetch(
        litellm_db, 'SELECT user_id, models FROM "LiteLLM_UserTable" WHERE user_id = ANY(:ids)', {"ids": ids}
    )
    return {r["user_id"]: list(r["models"] or []) for r in rows}


def _person(user_id: str, portal: dict[str, dict]) -> dict:
    row = portal.get(user_id) or {}
    return {
        "user_id": user_id,
        "display_name": row.get("display_name"),
        "email": row.get("email"),
        "logged_in": user_id in portal,
    }


# ─── endpoints ──────────────────────────────────────────────────────────────


@router.get("")
async def list_access_groups(
    _admin: CustomUser = Depends(require_super_user),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Every group in order (with its models, locked ones marked) and every model (editable = has a DB deployment)."""
    catalog = await _catalog(litellm)
    sql = 'SELECT entry, COUNT(*) AS n FROM "LiteLLM_UserTable", unnest(models) AS entry GROUP BY entry'
    counts = {r["entry"]: r["n"] for r in await _fetch(litellm_db, sql)}
    default, with_values = (await group_order(db)).default, await groups_with_values(db)
    members = {name: sorted(catalog.groups.get(name, {}).items()) for name in await _in_order(db, catalog)}
    groups = [
        {
            "name": name,
            "models": [{"model_name": m, "locked": locked} for m, locked in models],
            "locked": catalog.locked(name),
            "user_count": int(counts.get(name, 0)),
            "is_default": name == default,
            "has_limits": name in with_values,
        }
        for name, models in members.items()
    ]
    models = [{"model_name": name, **info} for name, info in sorted(catalog.models.items())]
    return {"groups": groups, "models": models}


class GroupNames(BaseModel):
    names: list[str]


@order_router.put("/api/admin/access-group-order")
async def save_access_group_order(
    body: GroupNames,
    admin: CustomUser = Depends(require_super_user),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """The first group that sets a value counts for someone in several.

    Names that are gone are dropped, and groups the sender did not know of keep their order behind the others.
    """
    catalog = await _catalog(litellm)
    current, default = await _in_order(db, catalog), (await group_order(db)).default
    sent = [name for name in dict.fromkeys(body.names) if name in current]
    names = sent + [name for name in current if name not in sent]
    await save_order(db, [name for name in names if name != default], admin.user_id)
    await db.commit()
    return {"names": await _in_order(db, catalog)}


@router.get("/model-users")
async def model_users(
    model: str,
    search: Search = "",
    page: Page = 1,
    page_size: PageSize = 50,
    _admin: CustomUser = Depends(require_super_user),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Users whose personal-key grant reaches ``model``: by name, through a group, or "all"."""
    catalog = await _catalog(litellm)
    groups = list((catalog.models.get(model) or {}).get("access_groups") or [])
    names = [model, *groups, ALL_PROXY_MODELS]
    total, rows = await page_of(db, litellm_db, names, search.strip(), page, page_size)
    portal = await _portal_users(db, [r["user_id"] for r in rows])
    users = []
    for r in rows:
        held = set(r["models"])
        via = (["direct"] if model in held else []) + (["all"] if ALL_PROXY_MODELS in held else [])
        users.append({**_person(r["user_id"], portal), "via": via + [g for g in groups if g in held]})
    return {
        "model": model,
        "access_groups": groups,
        "total": total,
        "page": page,
        "page_size": page_size,
        "users": users,
    }


@router.get("/{group}/users")
async def group_users(
    group: str,
    search: Search = "",
    page: Page = 1,
    page_size: PageSize = 50,
    _admin: CustomUser = Depends(require_super_user),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """The users whose grant names ``group``."""
    await _models_of(db, await _catalog(litellm), group)
    total, rows = await page_of(db, litellm_db, [group], search.strip(), page, page_size)
    ids = [r["user_id"] for r in rows]
    portal = await _portal_users(db, ids)
    keys: dict[str, int] = {}
    if ids:
        sql = (
            'SELECT user_id, COUNT(*) AS n FROM "LiteLLM_VerificationToken" '
            "WHERE team_id IS NULL AND user_id = ANY(:ids) GROUP BY user_id"
        )
        keys = {r["user_id"]: int(r["n"]) for r in await _fetch(litellm_db, sql, {"ids": ids})}
    users = [
        {
            **_person(r["user_id"], portal),
            "personal_access": grant_state(r["models"]),
            "personal_key_count": keys.get(r["user_id"], 0),
        }
        for r in rows
    ]
    return {"group": group, "total": total, "page": page, "page_size": page_size, "users": users}


class CreateGroupRequest(BaseModel):
    name: str
    model_names: list[str]


@router.post("")
async def create_access_group(
    body: CreateGroupRequest,
    admin: CustomUser = Depends(require_super_user),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """A new group comes behind the others, and before the one everybody gets."""
    catalog = await _catalog(litellm)
    name, others = body.name.strip(), await _in_order(db, catalog)
    if name in others:
        raise HTTPException(status_code=409, detail=f"access group {name!r} already exists")
    try:
        validate_group_name(name, model_names=set(catalog.models))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    models = _editable_names(catalog, body.model_names)
    if not models:
        raise HTTPException(status_code=400, detail="an access group needs at least one model")
    try:
        await litellm.create_access_group(name, models)
    except httpx.HTTPStatusError as e:
        raise _litellm_error(e)
    await forget_group_for_later(db, name)
    default = (await group_order(db)).default
    await save_order(db, [*(other for other in others if other != default), name], admin.user_id)
    await db.commit()
    return {"name": name, "model_names": models}


class UpdateGroupRequest(BaseModel):
    model_names: list[str]


@router.put("/{group}")
async def update_access_group(
    group: str,
    body: UpdateGroupRequest,
    _admin: CustomUser = Depends(require_super_user),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """The group's models become ``model_names``. Locked (config) members must stay listed.

    A model taken out stays out when another deployment of that name is registered again. A model that is not
    in LiteLLM now is not on the list, so nobody took it out: it comes back with its next registration."""
    catalog = await _catalog(litellm)
    members = await _models_of(db, catalog, group)
    locked = [m for m, is_locked in members.items() if is_locked]
    wanted = list(dict.fromkeys(n.strip() for n in body.model_names if n and n.strip()))
    dropped = [m for m in locked if m not in wanted]
    if dropped:
        raise HTTPException(
            status_code=400, detail=f"config.yaml models stay in the group: {', '.join(sorted(dropped))}"
        )
    # What LiteLLM tags: every wanted model with a DB deployment (a locked model may have one too).
    _editable_names(catalog, [n for n in wanted if n not in locked])
    db_models = [n for n in wanted if catalog.models[n]["editable"]]
    if not wanted:
        raise HTTPException(
            status_code=400, detail="an access group needs at least one model; delete the group instead"
        )
    try:
        if db_models:
            # LiteLLM only sees groups on DB models: one carried by config models alone is "new" to it.
            if group in catalog.on_db:
                await litellm.update_access_group(group, db_models)
            else:
                await litellm.create_access_group(group, db_models)
        elif group in catalog.on_db:
            await litellm.delete_access_group(group)  # untags the DB models; the config ones keep it
    except httpx.HTTPStatusError as e:
        raise _litellm_error(e)
    if taken_out := [m for m in members if m not in wanted]:
        await forget_group_for_later(db, group, taken_out)
        await db.commit()
    return {"name": group, "model_names": wanted}


@router.delete("/{group}")
async def delete_access_group(
    group: str,
    admin: CustomUser = Depends(require_super_user),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Remove the group from its models, then from every user's grant, then its budgets and limits: what is
    left of a deleted name would come back to life if a group of that name were created again."""
    catalog = await _catalog(litellm)
    order = await group_order(db)
    await _models_of(db, catalog, group)
    if group == order.default:
        raise HTTPException(409, "This group is given to everyone; choose another default group first")
    if catalog.locked(group):
        raise HTTPException(
            status_code=409, detail="config.yaml models carry this group; remove it from config.yaml first"
        )
    assigned_teams = await _fetch(
        litellm_db, 'SELECT team_id FROM "LiteLLM_TeamTable" WHERE :group = ANY(models)', {"group": group}
    )
    if assigned_teams:
        raise HTTPException(409, "Remove this group's team assignments before deleting it")
    if group in catalog.groups:
        await save_order(db, [name for name in await _in_order(db, catalog) if name != order.default], admin.user_id)
        await db.commit()
        try:
            await litellm.delete_access_group(group)
        except httpx.HTTPStatusError as e:
            raise _litellm_error(e)
    revoked = await remove(litellm_db, group, None)
    await forget_group(db, group)
    await db.commit()
    return {"name": group, "revoked_users": revoked}


class GroupUsersRequest(BaseModel):
    user_ids: list[str]
    dry_run: bool = False  # classify only (the add dialog's preview)


def _parse_ids(raw_ids: list[str]) -> list[tuple[str, str | None]]:
    """(input, canonical id or None) per distinct non-blank input, first occurrence kept."""
    seen: set[str] = set()
    out: list[tuple[str, str | None]] = []
    for raw in raw_ids:
        value = (raw or "").strip()
        if not value:
            continue
        uid = normalize_user_id(value)
        key = uid or value
        if key in seen:
            continue
        seen.add(key)
        out.append((value, uid))
    return out


@router.post("/{group}/users")
async def add_group_users(
    group: str,
    body: GroupUsersRequest,
    _admin: CustomUser = Depends(require_super_user),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Grant ``group`` to each user. A user with no LiteLLM row yet (never signed in) gets one
    now, marked so their first login still places them in the default teams."""
    await _models_of(db, await _catalog(litellm), group)
    parsed = _parse_ids(body.user_ids)
    ids = [uid for _, uid in parsed if uid]
    grants = await _grants(litellm_db, ids)
    portal = await _portal_users(db, ids)
    failed: set[str] = set()
    if not body.dry_run:
        new = {uid: (portal.get(uid) or {}).get("email") for uid in ids if uid not in grants}
        try:
            await add(litellm_db, group, grants)
            await add_ahead(litellm_db, group, new)
        except SQLAlchemyError:
            logger.exception("Could not put everyone in access group %s", group)
            await litellm_db.rollback()
            now = await _grants(litellm_db, ids)
            failed = {uid for uid in ids if group not in now.get(uid, [])}
    results = []
    for raw, uid in parsed:
        person = _person(uid, portal) if uid else {"logged_in": False, "display_name": None}
        if uid is None:
            status_ = "invalid"
        elif uid in failed:
            status_ = "error"
        elif uid not in grants:
            status_ = "pregranted"
        else:
            status_ = "already" if group in grants[uid] else "added"
        results.append(
            {
                "input": raw,
                "user_id": uid,
                "logged_in": person["logged_in"],
                "display_name": person["display_name"],
                "status": status_,
            }
        )
    return {"group": group, "dry_run": body.dry_run, "results": results}


@router.post("/{group}/users/remove")
async def remove_group_users(
    group: str,
    body: GroupUsersRequest,
    _admin: CustomUser = Depends(require_super_user),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Take ``group`` out of each user's grant. ``keeps_access`` says whether they can still use personal keys."""
    await _models_of(db, await _catalog(litellm), group)
    parsed = _parse_ids(body.user_ids)
    grants = await _grants(litellm_db, [uid for _, uid in parsed if uid])
    members, failed = [uid for uid, models in grants.items() if group in models], set()
    if not body.dry_run:
        try:
            await remove(litellm_db, group, members)
        except SQLAlchemyError:
            logger.exception("Could not take everyone out of access group %s", group)
            await litellm_db.rollback()
            failed = {uid for uid, models in (await _grants(litellm_db, members)).items() if group in models}
    results = []
    for raw, uid in parsed:
        if uid is None:
            status_ = "invalid"
        elif uid in failed:
            status_ = "error"
        else:
            status_ = "removed" if group in grants.get(uid, []) else "not_member"
        keeps = has_grant(remove_grant_entry(grants[uid], group)) if status_ == "removed" else None
        results.append({"input": raw, "user_id": uid, "status": status_, "keeps_access": keeps})
    return {"group": group, "dry_run": body.dry_run, "results": results}

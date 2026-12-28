"""Who may call a model, as the admin MCP changes it.

Three separate grants, each its own LiteLLM mechanism:

- a model access group: a label in each deployment's ``model_info.access_groups``, granted by
  putting the group's name in a team's, key's or user's ``models``. The portal's access-group
  page edits these; the functions here call its route functions, so the same rules apply.
- a unified access group: a ``LiteLLM_AccessGroupTable`` row whose ``access_model_names`` a team
  or key reaches through ``access_group_ids``. The portal shows these only; they are edited
  through LiteLLM's ``/v1/access_group`` API.
- one user's personal grant: ``LiteLLM_UserTable.models``. LiteLLM checks it only for the user's
  keys without a team.
"""

import httpx
from fastapi import HTTPException

from app.api import access_groups
from app.clients.litellm import get_litellm_client
from app.db.session import litellm_session_factory
from app.services.access_group_settings import forget_group_for_later
from app.services.personal_access import (
    ALL_PROXY_MODELS,
    PREGRANT_MARKER,
    access_groups_from_model_info,
    add_grant_entry,
    grant_state,
    normalize_user_id,
    remove_grant_entry,
)

# ─── model access groups ──────────────────────────────────────────────────────


async def list_model_groups(user, db):
    async with litellm_session_factory() as litellm_db:
        return await access_groups.list_access_groups(
            _admin=user, litellm=get_litellm_client(), db=db, litellm_db=litellm_db
        )


async def add_to_model_group(model_name, group, create_if_missing, user, db):
    litellm = get_litellm_client()
    catalog = await access_groups._catalog(litellm)
    if group in await access_groups._all_groups(db, catalog):
        members = list(catalog.groups.get(group, ()))
        if model_name in members:
            return {"group": group, "model_name": model_name, "status": "already", "models": members}
        body = access_groups.UpdateGroupRequest(model_names=[*members, model_name])
        result = await access_groups.update_access_group(group=group, body=body, _admin=user, litellm=litellm, db=db)
        status = "added"
    elif create_if_missing:
        body = access_groups.CreateGroupRequest(name=group, model_names=[model_name])
        result = await access_groups.create_access_group(body=body, admin=user, litellm=litellm, db=db)
        status = "created"
    else:
        raise HTTPException(
            404, f"model access group {group!r} does not exist; pass create_if_missing=true to create it"
        )
    return {"group": result["name"], "model_name": model_name, "status": status, "models": result["model_names"]}


async def remove_from_model_group(model_name, group, user, db):
    litellm = get_litellm_client()
    catalog = await access_groups._catalog(litellm)
    members = list(catalog.groups.get(group, ()))
    if model_name not in members:  # it may be out of LiteLLM for now, and go back into the group later
        found = await forget_group_for_later(db, group, [model_name])
        await db.commit()
        if not found:
            await access_groups._models_of(db, catalog, group)  # 404 for a group that is nowhere
        status = "removed" if found else "not_member"
        return {"group": group, "model_name": model_name, "status": status, "models": members}
    body = access_groups.UpdateGroupRequest(model_names=[m for m in members if m != model_name])
    result = await access_groups.update_access_group(group=group, body=body, _admin=user, litellm=litellm, db=db)
    return {"group": group, "model_name": model_name, "status": "removed", "models": result["model_names"]}


# ─── unified access groups ────────────────────────────────────────────────────


async def _unified_groups(litellm) -> list[dict]:
    try:
        return list(await litellm.list_unified_access_groups() or [])
    except httpx.HTTPStatusError as e:
        raise access_groups._litellm_error(e) from e


def _teams(group: dict) -> list[str]:
    return [t.get("name") or t.get("id") for t in group.get("assigned_teams") or []]


def _unified(groups: list[dict], ref: str) -> dict:
    """The group whose id is ``ref``, else the one group named ``ref``."""
    for group in groups:
        if group.get("access_group_id") == ref:
            return group
    named = [g for g in groups if g.get("access_group_name") == ref]
    if not named:
        raise HTTPException(404, f"unified access group {ref!r} not found")
    if len(named) > 1:
        ids = ", ".join(g["access_group_id"] for g in named)
        raise HTTPException(409, f"several unified access groups are named {ref!r} ({ids}); pass the id")
    return named[0]


async def list_unified(user, db):
    groups = await _unified_groups(get_litellm_client())
    return {
        "groups": [
            {
                "access_group_id": g.get("access_group_id"),
                "access_group_name": g.get("access_group_name"),
                "models": list(g.get("access_model_names") or []),
                "assigned_teams": _teams(g),
                "assigned_key_count": len(g.get("assigned_key_ids") or g.get("assigned_keys") or []),
            }
            for g in groups
        ]
    }


async def _change_unified(access_group, model_name, add: bool) -> dict:
    litellm = get_litellm_client()
    if add and model_name not in {r.get("model_name") for r in await litellm.get_model_info()}:
        raise HTTPException(400, f"unknown model {model_name!r}: use the name callers use (list_model_prices)")
    group = _unified(await _unified_groups(litellm), access_group)
    current = list(group.get("access_model_names") or [])
    if (model_name in current) == add:
        status, models = ("already" if add else "not_member"), current
    else:
        wanted = [*current, model_name] if add else [m for m in current if m != model_name]
        try:
            updated = await litellm.update_unified_access_group(group["access_group_id"], access_model_names=wanted)
        except httpx.HTTPStatusError as e:
            raise access_groups._litellm_error(e) from e
        status, models = ("added" if add else "removed"), list(updated.get("access_model_names") or wanted)
    return {
        "access_group_id": group["access_group_id"],
        "access_group_name": group.get("access_group_name"),
        "model_name": model_name,
        "status": status,
        "models": models,
        "assigned_teams": _teams(group),
    }


async def add_to_unified(access_group, model_name, user, db):
    return await _change_unified(access_group, model_name, add=True)


async def remove_from_unified(access_group, model_name, user, db):
    return await _change_unified(access_group, model_name, add=False)


# ─── one user's personal grant ────────────────────────────────────────────────


def _user_id(raw: str) -> str:
    uid = normalize_user_id(raw)
    if uid is None:
        raise ValueError(f"{raw!r} is not a valid user id")
    return uid


async def _grant_of(uid: str) -> list[str] | None:
    """The user row's ``models``, None when LiteLLM has no row for the user."""
    async with litellm_session_factory() as litellm_db:
        return (await access_groups._grants(litellm_db, [uid])).get(uid)


async def _write_grant(litellm, uid: str, models: list[str], *, create: bool = False, email: str | None = None) -> None:
    """Save the user row's ``models``. ``create``: LiteLLM has no row yet, so make one, marked so the
    user's first login still places them in the default teams (as the access-group page does)."""
    try:
        if create:
            await litellm.create_user(uid, email, models=models, metadata={PREGRANT_MARKER: True})
        else:
            await litellm.update_user(uid, models=models)
    except Exception as e:
        raise HTTPException(502, f"LiteLLM did not save the grant for {uid}; read it again before retrying") from e


async def grant_to_user(user_id, model_name, allow_pregrant, user, db):
    uid = _user_id(user_id)
    litellm = get_litellm_client()
    rows = await litellm.get_model_info()
    names = {r.get("model_name") for r in rows if r.get("model_name")}
    if model_name not in names and model_name not in access_groups_from_model_info(rows):
        raise HTTPException(400, f"unknown model or model access group {model_name!r}")
    current = await _grant_of(uid)
    portal = await access_groups._portal_users(db, [uid])
    if current is None:
        if uid not in portal and not allow_pregrant:
            raise HTTPException(
                404,
                f"{uid} has never signed in to the portal and has no LiteLLM user. Check the id, or pass "
                "allow_pregrant=true to grant it before their first login.",
            )
        models, status = [model_name], "pregranted"
        await _write_grant(litellm, uid, models, create=True, email=(portal.get(uid) or {}).get("email"))
    elif grant_state(current) == "all":
        models, status = current, "already_all"
    else:
        added = add_grant_entry(current, model_name)
        models, status = (current, "already") if added is None else (added, "granted")
        if added is not None:
            await _write_grant(litellm, uid, added)
    person = access_groups._person(uid, portal)
    return {
        "user_id": uid,
        "display_name": person["display_name"],
        "logged_in": person["logged_in"],
        "model_name": model_name,
        "status": status,
        "models": models,
        "personal_access": grant_state(models),
    }


async def revoke_from_user(user_id, model_name, user, db):
    uid = _user_id(user_id)
    current = await _grant_of(uid)
    if current is not None and grant_state(current) == "all":
        raise HTTPException(
            409,
            f"{uid} has every model (all-proxy-models), so one model cannot be taken out. Change their "
            "personal access to a custom list first.",
        )
    models = remove_grant_entry(current, model_name) if current is not None else None
    if models is None:
        return {
            "user_id": uid,
            "model_name": model_name,
            "status": "not_granted",
            "models": current or [],
            "personal_access": grant_state(current),
        }
    await _write_grant(get_litellm_client(), uid, models)
    return {
        "user_id": uid,
        "model_name": model_name,
        "status": "revoked",
        "models": models,
        "personal_access": grant_state(models),
    }


# ─── who can call a model ─────────────────────────────────────────────────────


_SHOWN = 100  # people of a model; a group for everyone has tens of thousands


def _team_via(team: dict, names: list[str]) -> list[str]:
    models = team.get("models") or []
    if not models:
        return ["all"]
    return ["all" if n == ALL_PROXY_MODELS else "direct" if n == names[0] else n for n in names if n in models]


async def model_access(model_name, user, db):
    litellm = get_litellm_client()
    catalog = await access_groups._catalog(litellm)
    if model_name not in catalog.models:
        raise HTTPException(404, f"no LiteLLM model is named {model_name!r}")
    groups = list(catalog.models[model_name]["access_groups"])
    async with litellm_session_factory() as litellm_db:
        users = await access_groups.model_users(
            model=model_name, page_size=_SHOWN, _admin=user, litellm=litellm, db=db, litellm_db=litellm_db
        )
        names = [model_name, *groups, ALL_PROXY_MODELS]
        # A team with an empty list reaches every model, as the team-access page reads it.
        teams = await access_groups._fetch(
            litellm_db,
            'SELECT team_id, team_alias, models FROM "LiteLLM_TeamTable" '
            "WHERE models && CAST(:names AS text[]) OR COALESCE(cardinality(models), 0) = 0 "
            "ORDER BY team_alias",
            {"names": names},
        )
    unified = [
        g
        for g in await _unified_groups(litellm)
        if {model_name, ALL_PROXY_MODELS} & set(g.get("access_model_names") or [])
    ]
    return {
        "model_name": model_name,
        "model_access_groups": groups,
        "users": users["users"],
        "user_count": users["total"],
        "teams": [{"team_id": t["team_id"], "team_alias": t["team_alias"], "via": _team_via(t, names)} for t in teams],
        "unified_access_groups": [
            {
                "access_group_id": g.get("access_group_id"),
                "access_group_name": g.get("access_group_name"),
                "assigned_teams": _teams(g),
            }
            for g in unified
        ],
    }

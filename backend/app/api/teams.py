"""Team management endpoints - proxies to LiteLLM + adds custom logic."""

from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.key_limits import effective_model_limits
from app.auth.deps import get_current_user
from app.auth.permissions import get_team_access, require_team_admin
from app.clients.litellm import LiteLLMClient, get_litellm_client
from app.db.models.custom_member_budget_boost import CustomMemberBudgetBoost
from app.db.models.custom_user import CustomUser, GlobalRole
from app.db.session import get_db, get_litellm_db
from app.services.member_budget_boost import apply_member_budget_boost, serialize_boost
from app.services.team_membership import remove_member_from_team
from app.services.usage_breakdown import key_directory, nest_by_key, usage_by_key_and_model

import json
import logging
from datetime import UTC, datetime

logger = logging.getLogger(__name__)

MEMBER_PREVIEW_LIMIT = 20
router = APIRouter(prefix="/api/teams", tags=["teams"])


async def _get_membership_duration(db: AsyncSession, team_id: str) -> str | None:
    """Get membership duration setting for a team."""
    result = await db.execute(
        text("SELECT value FROM custom_portal_settings WHERE key = :key"),
        {"key": f"team:{team_id}:membership_duration"},
    )
    return result.scalar() or None


async def _get_team_descriptions(db: AsyncSession, team_ids: list[str]) -> dict[str, str]:
    """Batch-fetch team descriptions from portal settings. Returns {team_id: text}."""
    if not team_ids:
        return {}
    key_to_tid = {f"team:{tid}:description": tid for tid in team_ids}
    result = await db.execute(
        text("SELECT key, value FROM custom_portal_settings WHERE key = ANY(:keys)"),
        {"keys": list(key_to_tid.keys())},
    )
    return {key_to_tid[r["key"]]: r["value"] for r in result.mappings()}


BUDGET_REQUEST_DAY_PRESETS = ["7", "30", "90", "365", "permanent"]


async def _get_budget_request_policy(db: AsyncSession, team_id: str) -> dict:
    """Team's budget-request bounds from portal settings. None/[] = unrestricted."""
    amt_key = f"team:{team_id}:budget_request_max_amount"
    days_key = f"team:{team_id}:budget_request_allowed_days"
    result = await db.execute(
        text("SELECT key, value FROM custom_portal_settings WHERE key IN (:amt, :days)"),
        {"amt": amt_key, "days": days_key},
    )
    rows = {r["key"]: r["value"] for r in result.mappings()}
    amt_raw = rows.get(amt_key)
    days_raw = rows.get(days_key)
    return {
        "budget_request_max_amount": float(amt_raw) if amt_raw else None,
        "budget_request_allowed_days": (
            [d for d in days_raw.split(",") if d] if days_raw else None
        ),
    }


async def _get_team_default_limits(db: AsyncSession, team_id: str) -> dict[str, int | None]:
    """Get team-scoped default TPM/RPM limits from portal settings. None when unset."""
    result = await db.execute(
        text(
            "SELECT key, value FROM custom_portal_settings "
            "WHERE key IN (:tpm_key, :rpm_key)"
        ),
        {
            "tpm_key": f"team:{team_id}:default_tpm_limit",
            "rpm_key": f"team:{team_id}:default_rpm_limit",
        },
    )
    rows = {r["key"]: r["value"] for r in result.mappings()}
    tpm_raw = rows.get(f"team:{team_id}:default_tpm_limit")
    rpm_raw = rows.get(f"team:{team_id}:default_rpm_limit")
    return {
        "default_tpm_limit": int(tpm_raw) if tpm_raw else None,
        "default_rpm_limit": int(rpm_raw) if rpm_raw else None,
    }


def _parse_duration(duration_str: str) -> "timedelta | None":
    """Parse duration string like '30d', '90d', '365d' to timedelta."""
    from datetime import timedelta
    import re
    match = re.match(r"^(\d+)([dhm])$", duration_str.strip().lower())
    if not match:
        return None
    value, unit = int(match.group(1)), match.group(2)
    if unit == "d":
        return timedelta(days=value)
    elif unit == "h":
        return timedelta(hours=value)
    elif unit == "m":
        return timedelta(days=value * 30)
    return None


async def _get_default_member_limits(litellm_db: AsyncSession, team_id: str) -> dict:
    """Default member budget + TPM/RPM from TeamTable metadata -> BudgetTable.

    These live on the team's shared default member budget row (the budget_id
    stored in metadata.team_member_budget_id). They are enforced at the
    team_member scope ({team_id}:{user_id}), so they apply per-member — across
    all of a member's keys, not per key — to every member without a dedicated
    override budget. Returns {"budget", "tpm", "rpm"} with None for unset.
    """
    empty = {"budget": None, "tpm": None, "rpm": None}
    result = await litellm_db.execute(
        text("SELECT metadata FROM \"LiteLLM_TeamTable\" WHERE team_id = :team_id"),
        {"team_id": team_id},
    )
    metadata = result.scalar()
    if not metadata or not isinstance(metadata, dict):
        return empty
    budget_id = metadata.get("team_member_budget_id")
    if not budget_id:
        return empty
    budget_result = await litellm_db.execute(
        text(
            "SELECT max_budget, tpm_limit, rpm_limit "
            "FROM \"LiteLLM_BudgetTable\" WHERE budget_id = :budget_id"
        ),
        {"budget_id": budget_id},
    )
    row = budget_result.mappings().first()
    if not row:
        return empty
    return {
        "budget": float(row["max_budget"]) if row["max_budget"] is not None else None,
        "tpm": int(row["tpm_limit"]) if row["tpm_limit"] is not None else None,
        "rpm": int(row["rpm_limit"]) if row["rpm_limit"] is not None else None,
    }


async def _get_hidden_team_settings(db: AsyncSession) -> tuple[set[str], set[str]]:
    """Hidden-team sets from portal settings: (discovery_hidden, strict_hidden).

    Default hiding ('hidden_teams') only removes a team from discovery — its
    members keep seeing it in my-teams/keys. Strict hiding
    ('hidden_teams_strict') hides it from members everywhere too; only super
    users see it. discovery_hidden is the union, so a strict team never
    reappears in discovery.
    """
    result = await db.execute(
        text(
            "SELECT key, value FROM custom_portal_settings "
            "WHERE key IN ('hidden_teams', 'hidden_teams_strict')"
        )
    )
    rows = {r["key"]: r["value"] for r in result.mappings()}
    base = set(json.loads(rows["hidden_teams"])) if rows.get("hidden_teams") else set()
    strict = set(json.loads(rows["hidden_teams_strict"])) if rows.get("hidden_teams_strict") else set()
    return base | strict, strict

_TEAM_COLUMNS = (
    "t.team_id, t.team_alias, t.max_budget, t.spend, "
    "t.budget_duration, t.budget_reset_at, t.models, "
    "t.members, t.admins"
)


def _row_to_team(row: Mapping[str, Any], preview_limit: int = MEMBER_PREVIEW_LIMIT) -> dict:
    """Convert a LiteLLM_TeamTable row to a lightweight team dict."""
    all_members: list[str] = list(row["members"] or [])
    all_admins: list[str] = list(row["admins"] or [])
    return {
        "team_id": row["team_id"],
        "team_alias": row["team_alias"],
        "max_budget": row["max_budget"],
        "spend": float(row["spend"]),
        "budget_duration": row["budget_duration"],
        "budget_reset_at": (row["budget_reset_at"].isoformat() if row["budget_reset_at"] else None),
        "models": list(row["models"] or []),
        "members": all_members[:preview_limit],
        "admins": all_admins[:preview_limit],
        "member_count": len(all_members),
        "admin_count": len(all_admins),
    }


async def _get_unified_access_groups(litellm_db: AsyncSession, team_ids: list[str]) -> dict[str, list[dict]]:
    """Unified access groups (``LiteLLM_AccessGroupTable``) each team links via ``access_group_ids``.

    When a team's own ``models`` deny a model, LiteLLM falls back to these groups'
    ``access_model_names`` (``can_team_access_model``), so their models are the team's too.
    Returns {team_id: [{access_group_id, access_group_name, models}]}.
    """
    if not team_ids:
        return {}
    result = await litellm_db.execute(
        text(
            "SELECT t.team_id, g.access_group_id, g.access_group_name, g.access_model_names "
            'FROM "LiteLLM_TeamTable" t '
            'JOIN "LiteLLM_AccessGroupTable" g ON g.access_group_id = ANY(t.access_group_ids) '
            "WHERE t.team_id = ANY(:team_ids) "
            "ORDER BY g.access_group_name"
        ),
        {"team_ids": team_ids},
    )
    groups: dict[str, list[dict]] = {}
    for r in result.mappings():
        groups.setdefault(r["team_id"], []).append(
            {
                "access_group_id": r["access_group_id"],
                "access_group_name": r["access_group_name"],
                "models": list(r["access_model_names"] or []),
            }
        )
    return groups


@router.get("")
async def list_my_teams(
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """List teams the current user belongs to (direct DB query)."""
    result = await litellm_db.execute(
        text(
            f"SELECT {_TEAM_COLUMNS} "
            'FROM "LiteLLM_TeamTable" t '
            'WHERE t.team_id = ANY('
            '    SELECT unnest(u.teams) FROM "LiteLLM_UserTable" u '
            '    WHERE u.user_id = :user_id'
            ') '
            'ORDER BY t.team_alias'
        ),
        {"user_id": user.user_id},
    )
    teams = [_row_to_team(r) for r in result.mappings()]

    # Members keep seeing their default-hidden teams here; only strict-hidden
    # teams disappear for non-super users.
    if user.global_role != GlobalRole.SUPER_USER:
        _, strict = await _get_hidden_team_settings(db)
        teams = [t for t in teams if t["team_id"] not in strict]

    descriptions = await _get_team_descriptions(db, [t["team_id"] for t in teams])
    unified = await _get_unified_access_groups(litellm_db, [t["team_id"] for t in teams])
    for t in teams:
        t["description"] = descriptions.get(t["team_id"])
        t["unified_access_groups"] = unified.get(t["team_id"], [])

    return {"teams": teams}


@router.get("/discover")
async def discover_teams(
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """List all available teams for discovery (direct DB query)."""
    # Fetch all teams
    all_result = await litellm_db.execute(
        text(f'SELECT {_TEAM_COLUMNS} FROM "LiteLLM_TeamTable" t ORDER BY t.team_alias'),
    )
    # Fetch user's current team memberships
    membership_result = await litellm_db.execute(
        text(
            'SELECT team_id FROM "LiteLLM_TeamMembership" WHERE user_id = :user_id '
            "UNION "
            "SELECT UNNEST(COALESCE(teams, ARRAY[]::text[])) AS team_id "
            'FROM "LiteLLM_UserTable" WHERE user_id = :user_id'
        ),
        {"user_id": user.user_id},
    )
    user_team_ids = {r["team_id"] for r in membership_result.mappings()}

    # Fetch user's pending join requests
    pending_result = await db.execute(
        text(
            "SELECT team_id FROM custom_team_join_requests "
            "WHERE requester_id = :user_id AND status = 'pending' AND request_type = 'join'"
        ),
        {"user_id": user.user_id},
    )
    pending_team_ids = {r["team_id"] for r in pending_result.mappings()}

    # Discovery hides BOTH modes for non-super users (default + strict).
    hidden = set()
    if user.global_role != GlobalRole.SUPER_USER:
        hidden, _ = await _get_hidden_team_settings(db)

    teams = []
    for row in all_result.mappings():
        team_id = row["team_id"]
        if team_id in hidden:
            continue
        all_members: list[str] = list(row["members"] or [])
        all_admins: list[str] = list(row["admins"] or [])
        is_member = (
            team_id in user_team_ids
            or user.user_id in all_members
            or user.user_id in all_admins
        )
        teams.append({
            "team_id": team_id,
            "team_alias": row["team_alias"],
            "models": list(row["models"] or []),
            "admins": all_admins,
            "is_member": is_member,
            "has_pending_request": team_id in pending_team_ids,
        })

    descriptions = await _get_team_descriptions(db, [t["team_id"] for t in teams])
    for t in teams:
        t["description"] = descriptions.get(t["team_id"])

    return {"teams": teams}


@router.get("/{team_id}")
async def get_team_detail(
    team_id: str,
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),  # noqa: ARG001 — kept for consistency
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Get detailed team info including budget, keys, models.

    Optimised for large teams (30K+ members, 90K+ keys):
    - Team metadata AND user keys are read directly from the DB
      (avoids LiteLLM /team/info fetching every key in the team).
    - Member/admin lists are truncated to first N for preview; total counts
      are returned separately.
    """
    # Direct DB read for team row (single row, fast even with 30K member IDs)
    result = await litellm_db.execute(
        text(
            "SELECT team_id, team_alias, max_budget, spend, budget_duration, "
            "       budget_reset_at, models, members, admins, metadata, tpm_limit, rpm_limit "
            'FROM "LiteLLM_TeamTable" WHERE team_id = :team_id'
        ),
        {"team_id": team_id},
    )
    row = result.mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Team not found")

    all_members: list[str] = list(row["members"] or [])
    all_admins: list[str] = list(row["admins"] or [])
    team_metadata: dict = row["metadata"] or {}

    # Fetch ONLY the current user's keys directly from DB (indexed on user_id + team_id)
    keys_result = await litellm_db.execute(
        text(
            "SELECT token, key_name, key_alias, team_id, user_id, "
            "       spend, max_budget, budget_duration, budget_reset_at, "
            "       models, expires, created_at, metadata, tpm_limit, rpm_limit "
            'FROM "LiteLLM_VerificationToken" '
            "WHERE user_id = :user_id AND team_id = :team_id "
            "ORDER BY created_at DESC"
        ),
        {"user_id": user.user_id, "team_id": team_id},
    )
    my_keys = [
        {
            "token": k["token"],
            "key_name": k["key_name"],
            "key_alias": (k["metadata"] or {}).get("display_alias", ""),
            "team_id": k["team_id"],
            "user_id": k["user_id"],
            "spend": float(k["spend"]),
            "max_budget": k["max_budget"],
            "budget_duration": k["budget_duration"],
            "budget_reset_at": (k["budget_reset_at"].isoformat() if k["budget_reset_at"] else None),
            "models": list(k["models"] or []),
            "expires": k["expires"].isoformat() if k["expires"] else None,
            "created_at": k["created_at"].isoformat() if k["created_at"] else None,
            "tpm_limit": k["tpm_limit"],
            "rpm_limit": k["rpm_limit"],
            **effective_model_limits(k["metadata"], team_metadata),
        }
        for k in keys_result.mappings()
    ]

    # Fetch user's team membership budget (spend + max_budget/duration/reset from BudgetTable)
    membership_result = await litellm_db.execute(
        text(
            "SELECT m.spend, b.max_budget, b.budget_duration, b.budget_reset_at, "
            "       b.tpm_limit, b.rpm_limit "
            'FROM "LiteLLM_TeamMembership" m '
            'LEFT JOIN "LiteLLM_BudgetTable" b ON m.budget_id = b.budget_id '
            "WHERE m.user_id = :user_id AND m.team_id = :team_id"
        ),
        {"user_id": user.user_id, "team_id": team_id},
    )
    membership_row = membership_result.mappings().first()

    return {
        "team": {
            "team_id": row["team_id"],
            "team_alias": row["team_alias"],
            "description": (await _get_team_descriptions(db, [team_id])).get(team_id),
            "max_budget": row["max_budget"],
            "spend": float(row["spend"]),
            "budget_duration": row["budget_duration"],
            "budget_reset_at": (row["budget_reset_at"].isoformat() if row["budget_reset_at"] else None),
            "models": list(row["models"] or []),
            "unified_access_groups": (await _get_unified_access_groups(litellm_db, [team_id])).get(team_id, []),
            "members": all_members[:MEMBER_PREVIEW_LIMIT],
            "admins": all_admins[:MEMBER_PREVIEW_LIMIT],
            "member_count": len(all_members),
            "admin_count": len(all_admins),
            # What LiteLLM applies to all keys of the team together.
            "tpm_limit": row["tpm_limit"],
            "rpm_limit": row["rpm_limit"],
            "model_tpm_limit": team_metadata.get("model_tpm_limit") or None,
            "model_rpm_limit": team_metadata.get("model_rpm_limit") or None,
        },
        "my_keys": my_keys,
        "default_member_budget": (_dml := await _get_default_member_limits(litellm_db, team_id))["budget"],
        "default_member_tpm_limit": _dml["tpm"],
        "default_member_rpm_limit": _dml["rpm"],
        "membership_duration": await _get_membership_duration(db, team_id),
        **(await _get_team_default_limits(db, team_id)),
        **(await _get_budget_request_policy(db, team_id)),
        "is_admin": user.global_role == GlobalRole.SUPER_USER or user.user_id in all_admins,
        "my_membership": {
            "spend": float(membership_row["spend"]) if membership_row else 0,
            "max_budget": membership_row["max_budget"] if membership_row else None,
            "budget_duration": membership_row["budget_duration"] if membership_row else None,
            "budget_reset_at": (membership_row["budget_reset_at"].isoformat() if membership_row and membership_row["budget_reset_at"] else None),
            "tpm_limit": membership_row["tpm_limit"] if membership_row else None,
            "rpm_limit": membership_row["rpm_limit"] if membership_row else None,
        },
    }


_MEMBER_SORT_COLUMNS = {
    "user_id": "tm.user_id",
    "spend": "tm.spend",
    "budget": "b.max_budget",
    "key_count": "key_count",
}


@router.get("/{team_id}/members")
async def list_team_members(
    team_id: str,
    page: int = 1,
    page_size: int = 50,
    search: str | None = None,
    sort_by: str = "user_id",
    sort_dir: str = "asc",
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """List team members with their key/budget info (admin only, paginated).

    sort_by: user_id | spend | budget | key_count (default: user_id)
    sort_dir: asc | desc (default: asc)
    """
    if sort_by not in _MEMBER_SORT_COLUMNS:
        raise HTTPException(status_code=400, detail=f"Invalid sort_by: {sort_by}")
    direction = "DESC" if sort_dir.lower() == "desc" else "ASC"
    sort_column = _MEMBER_SORT_COLUMNS[sort_by]
    # Push NULL budgets last when sorting by budget so "무제한/미설정" doesn't dominate.
    nulls_clause = " NULLS LAST" if sort_by == "budget" else ""

    # 1. Get team admins for role check
    result = await litellm_db.execute(
        text('SELECT admins FROM "LiteLLM_TeamTable" WHERE team_id = :team_id'),
        {"team_id": team_id},
    )
    row = result.mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Team not found")

    all_admins_set = set(row["admins"] or [])

    # Admin or super user check
    if user.global_role != GlobalRole.SUPER_USER and user.user_id not in all_admins_set:
        raise HTTPException(status_code=403, detail="Admin access required")

    # 2. Get members from TeamMembership table (source of truth)
    search_condition = ""
    search_params: dict = {"team_id": team_id}
    if search:
        search_condition = "AND tm.user_id ILIKE :search"
        search_params["search"] = f"%{search}%"

    count_result = await litellm_db.execute(
        text(f'SELECT COUNT(*) FROM "LiteLLM_TeamMembership" tm WHERE tm.team_id = :team_id {search_condition}'),
        search_params,
    )
    total = count_result.scalar() or 0

    # 3. Paginate via DB
    offset = (page - 1) * page_size
    order_clause = f"{sort_column} {direction}{nulls_clause}, tm.user_id ASC"
    membership_result = await litellm_db.execute(
        text(f"""
            SELECT tm.user_id, tm.spend AS membership_spend,
                   b.max_budget AS membership_max_budget,
                   b.tpm_limit AS membership_tpm_limit,
                   b.rpm_limit AS membership_rpm_limit,
                   COALESCE(kc.key_count, 0) AS key_count
            FROM "LiteLLM_TeamMembership" tm
            LEFT JOIN "LiteLLM_BudgetTable" b ON tm.budget_id = b.budget_id
            LEFT JOIN (
                SELECT user_id, COUNT(*)::int AS key_count
                FROM "LiteLLM_VerificationToken"
                WHERE team_id = :team_id
                GROUP BY user_id
            ) kc ON kc.user_id = tm.user_id
            WHERE tm.team_id = :team_id {search_condition}
            ORDER BY {order_clause}
            OFFSET :offset LIMIT :limit
        """),
        {**search_params, "offset": offset, "limit": page_size},
    )
    paged_rows = list(membership_result.mappings())
    paged_ids = [r["user_id"] for r in paged_rows]
    membership_budget = {
        r["user_id"]: {
            "spend": float(r["membership_spend"] or 0),
            "max_budget": float(r["membership_max_budget"]) if r["membership_max_budget"] is not None else None,
            "tpm_limit": int(r["membership_tpm_limit"]) if r["membership_tpm_limit"] is not None else None,
            "rpm_limit": int(r["membership_rpm_limit"]) if r["membership_rpm_limit"] is not None else None,
        }
        for r in paged_rows
    }

    if not paged_ids:
        return {"members": [], "total": total, "page": page, "page_size": page_size}

    # 4. Get keys for paginated members
    keys_result = await litellm_db.execute(
        text(
            "SELECT user_id, token, key_alias, key_name, spend, max_budget, "
            "       budget_duration, budget_reset_at, models, created_at, "
            "       tpm_limit, rpm_limit "
            'FROM "LiteLLM_VerificationToken" '
            "WHERE team_id = :team_id AND user_id = ANY(:member_ids) "
            "ORDER BY user_id, created_at DESC"
        ),
        {"team_id": team_id, "member_ids": paged_ids},
    )

    # 5. Group keys by user_id
    keys_by_user: dict[str, list[dict]] = {uid: [] for uid in paged_ids}
    for k in keys_result.mappings():
        keys_by_user[k["user_id"]].append(
            {
                "token": k["token"],
                "key_alias": k["key_alias"],
                "key_name": k["key_name"],
                "spend": float(k["spend"]),
                "max_budget": float(k["max_budget"]) if k["max_budget"] is not None else None,
                "budget_duration": k["budget_duration"],
                "budget_reset_at": (k["budget_reset_at"].isoformat() if k["budget_reset_at"] else None),
                "models": list(k["models"] or []),
                "created_at": k["created_at"].isoformat() if k["created_at"] else None,
                "tpm_limit": k["tpm_limit"],
                "rpm_limit": k["rpm_limit"],
            }
        )

    # 6. Get membership expiry info from portal DB
    expiry_result = await db.execute(
        text(
            "SELECT user_id, expires_at, status FROM custom_team_membership "
            "WHERE team_id = :team_id AND user_id = ANY(:member_ids)"
        ),
        {"team_id": team_id, "member_ids": paged_ids},
    )
    expiry_map = {
        r["user_id"]: {
            "expires_at": r["expires_at"].isoformat() if r["expires_at"] else None,
            "status": r["status"],
        }
        for r in expiry_result.mappings()
    }

    # 6b. Active budget boost per paged member (portal DB, scoped to this page's
    #     user_ids — so the badge is never limited by a team-wide fetch cap).
    #     At most one active boost per member (enforced on create).
    boost_result = await db.execute(
        select(CustomMemberBudgetBoost).where(
            CustomMemberBudgetBoost.team_id == team_id,
            CustomMemberBudgetBoost.user_id.in_(paged_ids),
            CustomMemberBudgetBoost.status == "active",
        )
    )
    boost_map = {b.user_id: serialize_boost(b) for b in boost_result.scalars().all()}

    # 7. Build member objects
    members = []
    for uid in paged_ids:
        user_keys = keys_by_user.get(uid, [])
        budget = membership_budget.get(uid, {"spend": 0, "max_budget": None, "tpm_limit": None, "rpm_limit": None})
        expiry = expiry_map.get(uid)
        members.append(
            {
                "user_id": uid,
                "is_admin": uid in all_admins_set,
                "key_count": len(user_keys),
                "total_spend": budget["spend"],
                "total_max_budget": budget["max_budget"],
                "total_tpm_limit": budget.get("tpm_limit"),
                "total_rpm_limit": budget.get("rpm_limit"),
                "expires_at": expiry["expires_at"] if expiry else None,
                "expiry_status": expiry["status"] if expiry else None,
                "active_boost": boost_map.get(uid),
                "keys": user_keys,
            }
        )

    return {"members": members, "total": total, "page": page, "page_size": page_size}


_USAGE_SORT_COLUMNS = {
    "user_id": "user_id",
    "total_tokens": "total_tokens",
    "api_requests": "api_requests",
    "spend": "spend",
}


@router.get("/{team_id}/usage")
async def team_usage_by_member(
    team_id: str,
    start_date: str,
    end_date: str,
    granularity: str = "day",
    sort_by: str = "spend",
    sort_dir: str = "desc",
    user: CustomUser = Depends(get_current_user),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Per-member usage (requests / tokens / spend) for a team over a date range.

    Aggregated from LiteLLM_DailyUserSpend, scoped to THIS team's keys so a
    member's usage in other teams is excluded. `start_date`/`end_date` are
    inclusive `YYYY-MM-DD` strings (the table stores date as a string).
    `granularity` (day|month) controls the time-series breakdown returned
    alongside the per-member totals. Any team member may call this: team
    admins and super users see every member, regular members get the response
    scoped to their own keys (members, totals, and series alike).
    """
    access = await get_team_access(user, team_id, litellm_db)

    if sort_by not in _USAGE_SORT_COLUMNS:
        raise HTTPException(status_code=400, detail=f"Invalid sort_by: {sort_by}")
    if granularity not in ("day", "month"):
        raise HTTPException(status_code=400, detail="granularity must be 'day' or 'month'")
    direction = "DESC" if sort_dir.lower() == "desc" else "ASC"
    sort_column = _USAGE_SORT_COLUMNS[sort_by]

    # Map this team's keys -> owning user_id so usage is attributed per member
    # (DailyUserSpend has no team_id; we scope by the team's api_keys). Deleted
    # keys count too — their usage stays in the team's history.
    directory = await key_directory(litellm_db, team_id=team_id)
    token_to_user = {tok: info.user_id for tok, info in directory.items()}
    if access != "admin":
        # Regular members only see their own usage.
        token_to_user = {tok: uid for tok, uid in token_to_user.items() if uid == user.user_id}
    if not token_to_user:
        return {
            "members": [],
            "series": [],
            "totals": {
                "total_tokens": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": 0,
                "api_requests": 0,
                "spend": 0.0,
            },
        }

    params = {
        "tokens": list(token_to_user.keys()),
        "start": start_date,
        "end": end_date,
    }

    # Per-key aggregation, then fold into per-user in Python (api_key -> user_id).
    per_key = await litellm_db.execute(
        text(
            "SELECT api_key, "
            "       SUM(prompt_tokens + completion_tokens) AS total_tokens, "
            "       SUM(prompt_tokens) AS input_tokens, "
            "       SUM(completion_tokens) AS output_tokens, "
            "       SUM(cache_read_input_tokens) AS cache_read_tokens, "
            "       SUM(api_requests) AS api_requests, "
            "       SUM(spend) AS spend "
            'FROM "LiteLLM_DailyUserSpend" '
            "WHERE api_key = ANY(:tokens) AND date >= :start AND date <= :end "
            "GROUP BY api_key"
        ),
        params,
    )
    by_user: dict[str, dict] = {}
    for r in per_key.mappings():
        uid = token_to_user.get(r["api_key"])
        if uid is None:
            continue
        acc = by_user.setdefault(
            uid,
            {
                "total_tokens": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": 0,
                "api_requests": 0,
                "spend": 0.0,
            },
        )
        acc["total_tokens"] += int(r["total_tokens"] or 0)
        acc["input_tokens"] += int(r["input_tokens"] or 0)
        acc["output_tokens"] += int(r["output_tokens"] or 0)
        acc["cache_read_tokens"] += int(r["cache_read_tokens"] or 0)
        acc["api_requests"] += int(r["api_requests"] or 0)
        acc["spend"] += float(r["spend"] or 0)

    members = [
        {"user_id": uid, **vals}
        for uid, vals in by_user.items()
    ]
    reverse = direction == "DESC"
    members.sort(
        key=lambda m: (m[sort_column], m["user_id"]),
        reverse=reverse,
    )

    totals = {
        "total_tokens": sum(m["total_tokens"] for m in members),
        "input_tokens": sum(m["input_tokens"] for m in members),
        "output_tokens": sum(m["output_tokens"] for m in members),
        "cache_read_tokens": sum(m["cache_read_tokens"] for m in members),
        "api_requests": sum(m["api_requests"] for m in members),
        "spend": sum(m["spend"] for m in members),
    }

    # Time series for the team (day or month bucket) for an optional trend chart.
    bucket_expr = "date" if granularity == "day" else "LEFT(date, 7)"
    series_result = await litellm_db.execute(
        text(
            f"SELECT {bucket_expr} AS bucket, "
            "       SUM(prompt_tokens + completion_tokens) AS total_tokens, "
            "       SUM(prompt_tokens) AS input_tokens, "
            "       SUM(completion_tokens) AS output_tokens, "
            "       SUM(cache_read_input_tokens) AS cache_read_tokens, "
            "       SUM(api_requests) AS api_requests, "
            "       SUM(spend) AS spend "
            'FROM "LiteLLM_DailyUserSpend" '
            "WHERE api_key = ANY(:tokens) AND date >= :start AND date <= :end "
            f"GROUP BY {bucket_expr} ORDER BY bucket ASC"
        ),
        params,
    )
    series = [
        {
            "bucket": r["bucket"],
            "total_tokens": int(r["total_tokens"] or 0),
            "input_tokens": int(r["input_tokens"] or 0),
            "output_tokens": int(r["output_tokens"] or 0),
            "cache_read_tokens": int(r["cache_read_tokens"] or 0),
            "api_requests": int(r["api_requests"] or 0),
            "spend": float(r["spend"] or 0),
        }
        for r in series_result.mappings()
    ]

    return {"members": members, "series": series, "totals": totals}


@router.get("/{team_id}/usage/{user_id}/by-key")
async def team_member_usage_by_key(
    team_id: str,
    user_id: str,
    start_date: str,
    end_date: str,
    user: CustomUser = Depends(get_current_user),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """One member's usage within a team, per key and then per model group.

    Same source and scoping as the team usage endpoint (LiteLLM_DailyUserSpend,
    restricted to this team's keys — deleted ones included), narrowed to the
    member's keys. Keys and their model groups are ordered by spend.
    `start_date`/`end_date` are inclusive `YYYY-MM-DD`. Team admins and super
    users may view any member; regular members only themselves.
    """
    access = await get_team_access(user, team_id, litellm_db)
    if access != "admin" and user_id != user.user_id:
        raise HTTPException(
            status_code=403,
            detail="Members can only view their own usage",
        )

    directory = await key_directory(litellm_db, team_id=team_id, user_id=user_id)
    if not directory:
        return {"user_id": user_id, "keys": []}
    rows = await usage_by_key_and_model(litellm_db, start=start_date, end=end_date, tokens=list(directory))
    return {"user_id": user_id, "keys": nest_by_key(rows, directory, {})}


class ChangeRoleRequest(BaseModel):
    user_id: str
    role: str  # "admin" or "member"


@router.post("/{team_id}/members/role")
async def change_member_role(
    team_id: str,
    body: ChangeRoleRequest,
    user: CustomUser = Depends(get_current_user),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Change a team member's role (admin <-> member). Requires team admin or super user."""
    if body.role not in ("admin", "member"):
        raise HTTPException(status_code=400, detail="Role must be 'admin' or 'member'")

    # Get team
    result = await litellm_db.execute(
        text('SELECT members, admins FROM "LiteLLM_TeamTable" WHERE team_id = :team_id'),
        {"team_id": team_id},
    )
    row = result.mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Team not found")

    all_members = list(row["members"] or [])
    all_admins = list(row["admins"] or [])

    # Permission check: must be team admin or super user
    if user.global_role != GlobalRole.SUPER_USER and user.user_id not in all_admins:
        raise HTTPException(status_code=403, detail="Admin access required")

    # Target must be a member of the team (check TeamMembership table too)
    is_team_member = body.user_id in all_members or body.user_id in all_admins
    if not is_team_member:
        membership_check = await litellm_db.execute(
            text('SELECT 1 FROM "LiteLLM_TeamMembership" WHERE user_id = :user_id AND team_id = :team_id'),
            {"user_id": body.user_id, "team_id": team_id},
        )
        if membership_check.scalar() is None:
            raise HTTPException(status_code=404, detail="User is not a member of this team")

    if body.role == "admin":
        if body.user_id in all_admins:
            return {"status": "unchanged", "message": "User is already an admin"}
        all_admins.append(body.user_id)
    else:
        if body.user_id not in all_admins:
            return {"status": "unchanged", "message": "User is already a member"}
        # Prevent removing the last admin (super_user can override)
        remaining_admins = [a for a in all_admins if a != body.user_id]
        if len(remaining_admins) == 0 and user.global_role != GlobalRole.SUPER_USER:
            raise HTTPException(status_code=400, detail="Cannot remove the last admin")
        all_admins.remove(body.user_id)
        # Ensure user stays in members
        if body.user_id not in all_members:
            all_members.append(body.user_id)

    await litellm_db.execute(
        text(
            'UPDATE "LiteLLM_TeamTable" SET admins = :admins, members = :members '
            "WHERE team_id = :team_id"
        ),
        {"admins": all_admins, "members": all_members, "team_id": team_id},
    )
    await litellm_db.commit()

    return {"status": "changed", "user_id": body.user_id, "new_role": body.role}


class ChangeBudgetRequest(BaseModel):
    max_budget: float
    tpm_limit: int | None = None
    rpm_limit: int | None = None


@router.put("/{team_id}/members/{member_id}/budget")
async def change_member_budget(
    team_id: str,
    member_id: str,
    body: ChangeBudgetRequest,
    user: CustomUser = Depends(get_current_user),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Set a team member's per-member budget (and optional TPM/RPM limits).

    Delegates to LiteLLM's /team/member_update, which clone-on-writes a
    dedicated budget row for this member when the membership still shares the
    team's default budget. That keeps each member's budget and rate limits
    isolated — editing one member never bleeds into others (the previous
    implementation reused any budget row with a matching amount, so two members
    set to the same budget silently shared one row). The tpm/rpm limits are
    enforced on a per-(team, user) counter, so they hold across all of the
    member's keys rather than multiplying per key. Requires team admin or super
    user.
    """
    await require_team_admin(user, team_id, litellm_db)

    await litellm.update_team_member(
        team_id,
        member_id,
        max_budget_in_team=body.max_budget,
        tpm_limit=body.tpm_limit,
        rpm_limit=body.rpm_limit,
    )

    return {
        "status": "changed",
        "user_id": member_id,
        "max_budget": body.max_budget,
        "tpm_limit": body.tpm_limit,
        "rpm_limit": body.rpm_limit,
    }


class CreateBudgetBoostRequest(BaseModel):
    max_budget: float
    expires_at: datetime


@router.post("/{team_id}/members/{member_id}/budget-boost", status_code=status.HTTP_201_CREATED)
async def create_budget_boost(
    team_id: str,
    member_id: str,
    body: CreateBudgetBoostRequest,
    user: CustomUser = Depends(get_current_user),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Temporarily raise a member's budget until expires_at.

    Snapshots the member's effective budget, applies max_budget via LiteLLM,
    and records the boost. A worker restores the snapshot at expiry. Requires
    team admin or super user.
    """
    await require_team_admin(user, team_id, litellm_db)
    boost = await apply_member_budget_boost(
        db, litellm, litellm_db,
        team_id=team_id, user_id=member_id,
        boost_max_budget=body.max_budget, expires_at=body.expires_at,
        created_by=user.user_id,
    )
    return serialize_boost(boost)


@router.delete("/{team_id}/members/{member_id}/budget-boost")
async def cancel_budget_boost(
    team_id: str,
    member_id: str,
    user: CustomUser = Depends(get_current_user),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Cancel an active boost early, restoring the snapshotted budget."""
    await require_team_admin(user, team_id, litellm_db)
    boost = (
        await db.execute(
            select(CustomMemberBudgetBoost).where(
                CustomMemberBudgetBoost.team_id == team_id,
                CustomMemberBudgetBoost.user_id == member_id,
                CustomMemberBudgetBoost.status == "active",
            )
        )
    ).scalar_one_or_none()
    if boost is None:
        raise HTTPException(status_code=404, detail="No active boost for this member")

    try:
        await litellm.update_team_member(
            team_id, member_id, max_budget_in_team=boost.original_max_budget
        )
    except Exception as e:  # noqa: BLE001 — leave active so the worker still reverts
        logger.exception("Boost cancel restore failed for %s/%s", team_id, member_id)
        raise HTTPException(status_code=502, detail=f"Failed to restore budget: {e}")

    boost.status = "cancelled"
    boost.reverted_at = datetime.now(UTC)
    await db.flush()
    return serialize_boost(boost)


@router.get("/{team_id}/budget-boosts")
async def list_budget_boosts(
    team_id: str,
    status_filter: str | None = None,
    page: int = 1,
    page_size: int = 50,
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Budget boosts for the team, newest first, paginated.

    ``status_filter`` scopes to one status (e.g. ``active``); None = all.
    ``total`` counts the filtered set so the UI can render page controls.
    """
    await require_team_admin(user, team_id, litellm_db)
    page = max(1, page)
    page_size = max(1, min(page_size, 200))
    where = [CustomMemberBudgetBoost.team_id == team_id]
    if status_filter:
        where.append(CustomMemberBudgetBoost.status == status_filter)
    total = (
        await db.execute(
            select(func.count()).select_from(CustomMemberBudgetBoost).where(*where)
        )
    ).scalar_one()
    rows = (
        await db.execute(
            select(CustomMemberBudgetBoost)
            .where(*where)
            .order_by(CustomMemberBudgetBoost.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()
    return {"boosts": [serialize_boost(r) for r in rows], "total": total}


class UpdateMemberKeyLimitsRequest(BaseModel):
    tpm_limit: int | None = None
    rpm_limit: int | None = None


@router.patch("/{team_id}/members/{member_id}/keys/{token}/limits")
async def update_member_key_limits(
    team_id: str,
    member_id: str,
    token: str,
    body: UpdateMemberKeyLimitsRequest,
    user: CustomUser = Depends(get_current_user),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Update TPM/RPM on a team member's key. Requires team admin or super user.

    Propagates the change to LiteLLM's VerificationToken via /key/update so the
    proxy's in-memory cache and DB stay in sync.
    """
    await require_team_admin(user, team_id, litellm_db)

    owner_result = await litellm_db.execute(
        text(
            'SELECT user_id, team_id FROM "LiteLLM_VerificationToken" WHERE token = :token'
        ),
        {"token": token},
    )
    owner_row = owner_result.mappings().first()
    if not owner_row:
        raise HTTPException(status_code=404, detail="Key not found")
    if owner_row["user_id"] != member_id or owner_row["team_id"] != team_id:
        raise HTTPException(status_code=400, detail="Key does not belong to this team/member")

    await litellm.update_key(token, tpm_limit=body.tpm_limit, rpm_limit=body.rpm_limit)
    return {"status": "updated", "tpm_limit": body.tpm_limit, "rpm_limit": body.rpm_limit}


class SetMemberExpiryRequest(BaseModel):
    expires_at: str | None = None  # ISO datetime string, null to remove


@router.put("/{team_id}/members/{member_id}/expiry")
async def set_member_expiry(
    team_id: str,
    member_id: str,
    body: SetMemberExpiryRequest,
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Set or remove membership expiry for a team member. Requires team admin."""
    await require_team_admin(user, team_id, litellm_db)

    if body.expires_at:
        from datetime import datetime as _dt
        expires_at = _dt.fromisoformat(body.expires_at)
        await db.execute(
            text(
                "INSERT INTO custom_team_membership (id, user_id, team_id, expires_at, status) "
                "VALUES (gen_random_uuid(), :user_id, :team_id, :expires_at, 'active') "
                "ON CONFLICT (user_id, team_id) DO UPDATE SET expires_at = :expires_at, status = 'active'"
            ),
            {"user_id": member_id, "team_id": team_id, "expires_at": expires_at},
        )
        return {"status": "set", "user_id": member_id, "expires_at": expires_at.isoformat()}
    else:
        await db.execute(
            text("DELETE FROM custom_team_membership WHERE user_id = :user_id AND team_id = :team_id"),
            {"user_id": member_id, "team_id": team_id},
        )
        return {"status": "removed", "user_id": member_id, "expires_at": None}


@router.delete("/{team_id}/members/{member_id}")
async def remove_team_member(
    team_id: str,
    member_id: str,
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    """Remove a member from the team. Requires team admin or super user."""
    result = await litellm_db.execute(
        text('SELECT members, admins FROM "LiteLLM_TeamTable" WHERE team_id = :team_id'),
        {"team_id": team_id},
    )
    row = result.mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Team not found")

    all_admins = list(row["admins"] or [])

    # Permission check
    if user.global_role != GlobalRole.SUPER_USER and user.user_id not in all_admins:
        raise HTTPException(status_code=403, detail="Admin access required")
    # Cannot remove yourself
    if member_id == user.user_id:
        raise HTTPException(status_code=400, detail="자기 자신은 삭제할 수 없습니다.")
    # Cannot remove the last admin
    if member_id in all_admins and len(all_admins) <= 1:
        raise HTTPException(status_code=400, detail="마지막 관리자는 삭제할 수 없습니다.")

    await remove_member_from_team(litellm, litellm_db, db, team_id=team_id, user_id=member_id)
    return {"status": "removed", "user_id": member_id, "team_id": team_id}


class UpdateTeamSettingsRequest(BaseModel):
    default_member_budget: float | None = None
    # Per-member default TPM/RPM, stored on the team's shared default member
    # budget (team_member scope). Distinct from default_tpm_limit/rpm_limit
    # below, which seed a new KEY's limits at generation time.
    default_member_tpm_limit: int | None = None
    default_member_rpm_limit: int | None = None
    membership_duration: str | None = None  # e.g. "90d", "180d", "365d"
    default_tpm_limit: int | None = None
    default_rpm_limit: int | None = None
    description: str | None = None
    budget_request_max_amount: float | None = None
    budget_request_allowed_days: list[str] | None = None


def _changed_member_budget_kwargs(updates: dict, current: dict) -> dict:
    """LiteLLM /team/update kwargs for ONLY the member-budget fields whose value
    actually changed vs ``current`` ({"budget","tpm","rpm"}).

    Returns {} when the member-budget group is unchanged. This is the guard that
    stops a settings save that isn't touching the member budget (e.g. only the
    description or TPM changed, while the frontend re-sends every field) from
    forwarding ``team_member_budget``/tpm/rpm to LiteLLM — which would make it
    rewrite ``metadata.team_member_budget_id`` and re-upsert the shared default
    member budget row, releasing the team's default member budget.
    """
    kwargs: dict = {}
    if "default_member_budget" in updates and updates["default_member_budget"] != current["budget"]:
        kwargs["team_member_budget"] = updates["default_member_budget"]
    if "default_member_tpm_limit" in updates and updates["default_member_tpm_limit"] != current["tpm"]:
        kwargs["team_member_tpm_limit"] = updates["default_member_tpm_limit"]
    if "default_member_rpm_limit" in updates and updates["default_member_rpm_limit"] != current["rpm"]:
        kwargs["team_member_rpm_limit"] = updates["default_member_rpm_limit"]
    return kwargs


@router.put("/{team_id}/settings")
async def update_team_settings(
    team_id: str,
    body: UpdateTeamSettingsRequest,
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Update team settings. Requires team admin or super user."""
    await require_team_admin(user, team_id, litellm_db)

    updates = body.model_dump(exclude_unset=True)
    if not updates:
        return {"status": "unchanged"}

    # Validate the opt-in budget-request bounds up front — before any LiteLLM or
    # portal-settings write — so a bad value can never push a partial change.
    _amt = updates.get("budget_request_max_amount")
    if _amt not in (None, "") and float(_amt) <= 0:
        raise HTTPException(status_code=400, detail="budget_request_max_amount must be positive")
    _bad_presets = [
        d for d in (updates.get("budget_request_allowed_days") or [])
        if d not in BUDGET_REQUEST_DAY_PRESETS
    ]
    if _bad_presets:
        raise HTTPException(status_code=400, detail=f"Invalid period presets: {_bad_presets}")

    # Default member budget + per-member TPM/RPM all live on the team's shared
    # default member budget row (team_member scope, keyed off
    # metadata.team_member_budget_id); they apply per-member (across all of a
    # member's keys) to everyone without a dedicated override budget.
    #
    # Forward ONLY the member-budget fields that actually changed. The frontend
    # re-sends every field on each save, so without this diff a save that doesn't
    # touch the member budget (e.g. only the description or TPM changed) would
    # still push team_member_budget to /team/update, making LiteLLM rewrite
    # metadata.team_member_budget_id and re-upsert the shared budget row —
    # releasing the team's default member budget.
    current_member_limits = await _get_default_member_limits(litellm_db, team_id)
    member_budget_kwargs = _changed_member_budget_kwargs(updates, current_member_limits)
    if member_budget_kwargs:
        await litellm.update_team(team_id, **member_budget_kwargs)

    # Store team-scoped portal settings (membership_duration, default TPM/RPM).
    portal_setting_keys = {
        "membership_duration": f"team:{team_id}:membership_duration",
        "default_tpm_limit": f"team:{team_id}:default_tpm_limit",
        "default_rpm_limit": f"team:{team_id}:default_rpm_limit",
        "description": f"team:{team_id}:description",
    }
    for field, key in portal_setting_keys.items():
        if field not in updates:
            continue
        raw = updates[field]
        value = "" if raw is None or raw == "" else str(raw)
        if value:
            await db.execute(
                text(
                    "INSERT INTO custom_portal_settings (key, value, updated_by) "
                    "VALUES (:key, :value, :updated_by) "
                    "ON CONFLICT (key) DO UPDATE SET value = :value, updated_by = :updated_by"
                ),
                {"key": key, "value": value, "updated_by": user.user_id},
            )
        else:
            await db.execute(
                text("DELETE FROM custom_portal_settings WHERE key = :key"),
                {"key": key},
            )

    # Budget-request bounds (opt-in). max_amount stored as a string; allowed_days
    # as a CSV of preset tokens validated against the fixed set. Empty -> delete.
    if "budget_request_max_amount" in updates:
        amt_key = f"team:{team_id}:budget_request_max_amount"
        amt = updates["budget_request_max_amount"]
        if amt is None or amt == "":
            await db.execute(text("DELETE FROM custom_portal_settings WHERE key = :key"), {"key": amt_key})
        else:
            await db.execute(
                text(
                    "INSERT INTO custom_portal_settings (key, value, updated_by) "
                    "VALUES (:key, :value, :updated_by) "
                    "ON CONFLICT (key) DO UPDATE SET value = :value, updated_by = :updated_by"
                ),
                {"key": amt_key, "value": str(amt), "updated_by": user.user_id},
            )
    if "budget_request_allowed_days" in updates:
        days_key = f"team:{team_id}:budget_request_allowed_days"
        days = updates["budget_request_allowed_days"] or []
        if days:
            await db.execute(
                text(
                    "INSERT INTO custom_portal_settings (key, value, updated_by) "
                    "VALUES (:key, :value, :updated_by) "
                    "ON CONFLICT (key) DO UPDATE SET value = :value, updated_by = :updated_by"
                ),
                {"key": days_key, "value": ",".join(days), "updated_by": user.user_id},
            )
        else:
            await db.execute(text("DELETE FROM custom_portal_settings WHERE key = :key"), {"key": days_key})

    return {"status": "updated", "team_id": team_id, **updates}

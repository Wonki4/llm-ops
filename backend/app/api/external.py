"""External API endpoints - authenticated via API key for external system integration."""

import hashlib
import hmac
import logging
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.keys import require_personal_access
from app.api.model_rate_limits import rules_for_gateway
from app.auth.jwt import verify_token
from app.clients.litellm import LiteLLMClient, get_litellm_client
from app.config import settings
from app.db.models import CustomTrustedSystem
from app.db.session import get_db, get_litellm_db
from app.services.budget_periods import known_period, parse
from app.services.litellm_totals import start_with, totals_of
from app.services.model_budgets import SpendRow, Subject, add_spend, in_total, left_out, spent_in
from app.services.model_rate_limits import key_owners
from app.services.sso_keys import get_or_issue_sso_key
from app.services.subject_limits import follow_litellm, follow_rate
from app.services.user_provisioning import (
    IdentityMismatchError,
    auto_provision_user,
    canonical_user_id,
    upsert_portal_user,
)


def hash_system_secret(secret: str) -> str:
    """SHA-256 hex digest of a trusted-system shared secret."""
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/external", tags=["external"])


async def verify_external_api_key(x_api_key: str = Header(...)) -> str:
    """Verify external API key from X-Api-Key header."""
    if not settings.external_api_key:
        raise HTTPException(status_code=503, detail="External API not configured")
    if x_api_key != settings.external_api_key:
        raise HTTPException(status_code=401, detail="Invalid API key")
    return x_api_key


class UpdateTeamBudgetRequest(BaseModel):
    max_budget: float | None = Field(None, ge=0, allow_inf_nan=False)
    budget_duration: str | None = None  # e.g. "30d", "1mo"
    tpm_limit: int | None = None
    rpm_limit: int | None = None


class UpsertTeamBudgetByNameRequest(UpdateTeamBudgetRequest):
    create_if_missing: bool = False


async def _resolve_team(
    litellm_db: AsyncSession,
    *,
    team_id: str | None = None,
    team_alias: str | None = None,
    missing_ok: bool = False,
) -> dict | None:
    """Return the team row matching team_id or team_alias.

    Raises 404 when no match (unless missing_ok=True, then returns None).
    Raises 409 when team_alias matches multiple teams.
    Exactly one of team_id / team_alias must be provided.
    """
    if team_id is not None:
        result = await litellm_db.execute(
            text('SELECT team_id, team_alias FROM "LiteLLM_TeamTable" WHERE team_id = :team_id'),
            {"team_id": team_id},
        )
        row = result.mappings().first()
        if not row:
            if missing_ok:
                return None
            raise HTTPException(status_code=404, detail=f"Team {team_id} not found")
        return dict(row)

    result = await litellm_db.execute(
        text('SELECT team_id, team_alias FROM "LiteLLM_TeamTable" WHERE team_alias = :team_alias'),
        {"team_alias": team_alias},
    )
    rows = list(result.mappings())
    if not rows:
        if missing_ok:
            return None
        raise HTTPException(status_code=404, detail=f"Team with name '{team_alias}' not found")
    if len(rows) > 1:
        raise HTTPException(
            status_code=409,
            detail={
                "message": f"Multiple teams share the name '{team_alias}'. Use team_id instead.",
                "team_ids": [r["team_id"] for r in rows],
            },
        )
    return dict(rows[0])


def _to_follow(updates: dict) -> dict:
    """What the gateway's budget takes over. An amount for a period it cannot count says nothing about it."""
    duration = updates.get("budget_duration")
    period = known_period(duration)
    if duration and period is None:
        return {}
    given = {"budget": updates["max_budget"]} if "max_budget" in updates else {}
    return given | ({"period": period} if period else {})


async def _save_team_budget(
    db: AsyncSession, litellm: LiteLLMClient, litellm_db: AsyncSession, team_id: str, updates: dict
) -> None:
    """Save in LiteLLM what was given. The gateway's values over all models follow, where some apply to the team."""
    team, at = Subject("team", team_id), datetime.now(UTC)
    await follow_rate(db, team, "external-api", updates)
    before, of_time = await totals_of(litellm_db, team), None
    if before and (given := _to_follow(updates)):
        of_time = await follow_litellm(db, team, "external-api", held=before.window(at), at=at, **given)
    await litellm.update_team(team_id, **updates)
    if of_time and updates.get("budget_duration"):
        await start_with(litellm_db, team, before, of_time, at)


async def _apply_team_budget_update(
    db: AsyncSession,
    litellm: LiteLLMClient,
    litellm_db: AsyncSession,
    team_row: dict,
    body: UpdateTeamBudgetRequest,
) -> dict:
    """Apply budget update to LiteLLM and log. Returns response payload."""
    updates = body.model_dump(exclude_unset=True)
    if not updates:
        return {
            "status": "unchanged",
            "team_id": team_row["team_id"],
            "team_alias": team_row["team_alias"],
        }

    update_kwargs: dict = {}
    for key in ("max_budget", "budget_duration", "tpm_limit", "rpm_limit"):
        if key in updates:
            update_kwargs[key] = updates[key]

    await _save_team_budget(db, litellm, litellm_db, team_row["team_id"], update_kwargs)

    logger.info(
        "External API: updated team %s (%s) budget: %s",
        team_row["team_id"],
        team_row["team_alias"],
        update_kwargs,
    )

    return {
        "status": "updated",
        "team_id": team_row["team_id"],
        "team_alias": team_row["team_alias"],
        **update_kwargs,
    }


@router.put("/teams/{team_id}/budget")
async def update_team_budget(
    team_id: str,
    body: UpdateTeamBudgetRequest,
    _key: str = Depends(verify_external_api_key),
    db: AsyncSession = Depends(get_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Update a team's budget settings by team_id. Requires X-Api-Key header.

    Fields:
    - max_budget: maximum budget (dollars). null to remove limit.
    - budget_duration: reset period (e.g. "30d", "1mo"). null to remove.
    - tpm_limit: tokens-per-minute limit. null to remove.
    - rpm_limit: requests-per-minute limit. null to remove.
    """
    team_row = await _resolve_team(litellm_db, team_id=team_id)
    assert team_row is not None  # missing_ok defaults to False
    return await _apply_team_budget_update(db, litellm, litellm_db, team_row, body)


@router.put("/teams/by-name/{team_alias}/budget")
async def update_team_budget_by_name(
    team_alias: str,
    body: UpsertTeamBudgetByNameRequest,
    _key: str = Depends(verify_external_api_key),
    db: AsyncSession = Depends(get_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Update a team's budget settings by team name (team_alias).

    Returns 409 Conflict if multiple teams share the same name; use team_id
    in that case.

    Set `create_if_missing: true` to auto-create the team when no match is
    found. New teams can call models once access is granted. They start with
    no admins and the budget fields supplied in this request.
    """
    team_row = await _resolve_team(
        litellm_db, team_alias=team_alias, missing_ok=body.create_if_missing
    )
    if team_row is None:
        # Auto-create requested and no existing team matched.
        update_fields = body.model_dump(
            exclude_unset=True, exclude={"create_if_missing"}
        )
        new_team = await litellm.create_team(
            team_alias=team_alias,
            **update_fields,
        )
        new_team_id = new_team.get("team_id", "")
        if given := _to_follow(update_fields):
            await follow_litellm(db, Subject("team", new_team_id), "external-api", held=None, **given)
        await follow_rate(db, Subject("team", new_team_id), "external-api", update_fields)
        logger.info(
            "External API: created team %s (%s) via create_if_missing with %s",
            new_team_id,
            team_alias,
            update_fields,
        )
        return {
            "status": "created",
            "team_id": new_team_id,
            "team_alias": team_alias,
            **update_fields,
        }
    return await _apply_team_budget_update(db, litellm, litellm_db, team_row, body)


class SystemAuthRequest(BaseModel):
    system_id: str
    secret: str


class SystemAuthResponse(BaseModel):
    litellm_key: str
    system_id: str
    name: str


@router.post("/system-auth", response_model=SystemAuthResponse)
async def system_auth(
    body: SystemAuthRequest,
    _key: str = Depends(verify_external_api_key),
    db: AsyncSession = Depends(get_db),
) -> SystemAuthResponse:
    """Resolve a trusted system (system_id + shared secret) to its LiteLLM key.

    Used by the inference gateway to authenticate keyless requests that arrive
    with only an identity header (e.g. emp-no). Returns a uniform 401 for
    unknown, disabled, or mismatched-secret systems so callers cannot probe
    which systems exist.
    """
    result = await db.execute(
        select(CustomTrustedSystem).where(CustomTrustedSystem.system_id == body.system_id)
    )
    system = result.scalar_one_or_none()

    # Always hash the provided secret and compare in constant time, even when
    # the system is missing, to avoid leaking existence via timing.
    expected_hash = system.secret_hash if system is not None else ""
    secret_ok = hmac.compare_digest(expected_hash, hash_system_secret(body.secret))

    if system is None or not system.enabled or not secret_ok:
        logger.warning("System auth failed for system_id=%s", body.system_id)
        raise HTTPException(status_code=401, detail="Invalid system credentials")

    return SystemAuthResponse(
        litellm_key=system.litellm_key,
        system_id=system.system_id,
        name=system.name,
    )


class TokenAuthRequest(BaseModel):
    token: str  # the caller's Keycloak access token, forwarded by the gateway
    team_id: str | None = None  # None → the user's personal SSO key


class TokenAuthResponse(BaseModel):
    litellm_key: str
    user_id: str
    team_id: str | None
    expires_at: int | None  # the token's `exp`; the gateway never caches past it


@router.post("/token-auth", response_model=TokenAuthResponse)
async def token_auth(
    body: TokenAuthRequest,
    _key: str = Depends(verify_external_api_key),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> TokenAuthResponse:
    """Swap a user's Keycloak access token for their gateway SSO key.

    Called by the inference gateway when a web app forwards the user's token.
    The token must be valid for ``settings.gateway_token_audience`` and issued
    to an allowed client (``gateway_allowed_azp``). Token problems are a uniform
    401; missing personal access or team membership is a 403 with a reason.
    """
    if not settings.gateway_sso_enabled:
        raise HTTPException(status_code=404, detail="Gateway SSO is disabled")
    if not settings.gateway_allowed_azp:
        # Fail closed: an empty allowlist would accept any client able to get aud=litellm-gateway.
        logger.error("Gateway SSO is enabled but APP_GATEWAY_ALLOWED_AZP is empty")
        raise HTTPException(status_code=503, detail="Gateway SSO is not configured")

    try:
        token = await verify_token(body.token, audience=settings.gateway_token_audience)
    except ValueError as e:
        logger.warning("Gateway SSO token rejected: %s", e)
        raise HTTPException(status_code=401, detail="Invalid token") from e
    if token.azp not in settings.gateway_allowed_azp:
        logger.warning("Gateway SSO token from disallowed client azp=%s", token.azp)
        raise HTTPException(status_code=401, detail="Invalid token")

    user_id = canonical_user_id(token)
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid token")

    # A user may reach the gateway before ever opening the portal.
    try:
        await upsert_portal_user(db, token)
    except IdentityMismatchError as e:
        raise HTTPException(status_code=401, detail="Invalid token") from e  # uniform, as for any token problem
    await auto_provision_user(db, litellm_db, user_id, token.email or "")

    team_id = (body.team_id or "").strip() or None
    if team_id is None:
        await require_personal_access(db, litellm_db, user_id)
    else:
        member = (
            await litellm_db.execute(
                text('SELECT 1 FROM "LiteLLM_TeamMembership" WHERE user_id = :user_id AND team_id = :team_id'),
                {"user_id": user_id, "team_id": team_id},
            )
        ).first()
        if member is None:
            raise HTTPException(status_code=403, detail="You are not a member of this team")

    key = await get_or_issue_sso_key(litellm, db, litellm_db, user_id=user_id, team_id=team_id)
    return TokenAuthResponse(litellm_key=key, user_id=user_id, team_id=team_id, expires_at=token.exp)


@router.get("/rate-limits")
async def rate_limits(
    _key: str = Depends(verify_external_api_key),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    """All limits and budgets per model. The inference gateway keeps them and asks again twice a minute."""
    return await rules_for_gateway(db, litellm_db, litellm)


KeyHash = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]  # SHA-256 of the key, as LiteLLM stores it


class KeyOwnersRequest(BaseModel):
    key_hashes: list[KeyHash] = Field(max_length=1000)


@router.post("/key-owners")
async def read_key_owners(
    body: KeyOwnersRequest,
    _key: str = Depends(verify_external_api_key),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Whose keys these are, for the limits of users and teams."""
    return {"owners": await key_owners(litellm_db, body.key_hashes)}


class SpendBatch(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    rows: list[SpendRow]


@router.post("/spend")
async def add_spend_of_gateway(
    body: SpendBatch,
    _key: str = Depends(verify_external_api_key),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """Costs a gateway counted. Sending the same batch again adds nothing."""
    return {"added": await add_spend(db, litellm_db, body.id, body.rows)}


class SpendTotal(BaseModel):
    window: Annotated[str, AfterValidator(parse)]
    scope: Literal["user", "team_user", "key", "team"]
    team_id: str = ""
    user_id: str = ""
    key_hash: str = ""
    model: str


class SpendTotalsRequest(BaseModel):
    totals: list[SpendTotal] = Field(max_length=1000)


@router.post("/spend-totals")
async def read_spend_totals(
    body: SpendTotalsRequest,
    _key: str = Depends(verify_external_api_key),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """What was spent so far, in nano-dollars and in the order asked. A gateway starts its totals in Redis with it.

    Its total of all models may leave some out. A backend from before that says 0 for such a name, so this one says
    that it knows them.
    """
    asked = [((Subject(t.scope, t.team_id, t.user_id, t.key_hash), t.window), t.model) for t in body.totals]
    spent = await spent_in(db, {of for of, _ in asked})
    nanos = [
        spent[of].get(model, 0) if (without := left_out(model)) is None else in_total(spent[of], without)
        for of, model in asked
    ]
    return {"nanos": nanos, "knows_left_out": True}

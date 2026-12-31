"""Model catalog CRUD endpoints (Super User only) + public model list."""

import logging
import time
import uuid
from datetime import datetime

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func as sa_func
from sqlalchemy import select
from sqlalchemy import text as sa_text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.teams import _get_unified_access_groups
from app.auth.deps import get_current_user, require_super_user
from app.auth.permissions import get_team_access
from app.clients.litellm import BASE_PRICE_FIELDS, LiteLLMClient, get_litellm_client
from app.config import settings
from app.db.models.custom_benchmark_run import CustomBenchmarkRun
from app.db.models.custom_model_catalog import CustomModelCatalog, ModelStatus
from app.db.models.custom_model_cost_schedule import CustomModelCostSchedule
from app.db.models.custom_model_status_history import CustomModelStatusHistory
from app.db.models.custom_user import CustomUser, GlobalRole
from app.db.session import get_db, get_litellm_db
from app.services.cluster_prometheus import latency_config_revision
from app.services.input_rules import in_effect, rule_of
from app.services.latency_cache import cached_latency
from app.services.latency_inventory import inventory_source, read_latency_inventory
from app.services.model_live_latency import model_live_latency
from app.services.model_registry import merge_models
from app.services.model_registry import public_model_info as _sanitize_litellm_info
from app.services.personal_access import access_groups_from_model_info

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/models", tags=["models"])


class CreateModelCatalogEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model_name: str
    display_name: str
    description: str | None = None
    icon_url: str | None = None
    status: ModelStatus = ModelStatus.TESTING
    status_schedule: dict | None = None  # {"testing": "2026-01-15", "lts": "2026-03-01", ...}
    visible: bool = True
    is_external: bool = False  # True: catalog-only (skip LiteLLM existence check)


class UpdateModelCatalogEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str | None = None
    description: str | None = None
    icon_url: str | None = None
    status: ModelStatus | None = None
    status_schedule: dict | None = None
    visible: bool | None = None


def _serialize_model(m: CustomModelCatalog) -> dict:
    return {
        "id": str(m.id),
        "model_name": m.model_name,
        "display_name": m.display_name,
        "description": m.description,
        "icon_url": m.icon_url,
        "status": m.status.value,
        "status_schedule": m.status_schedule,
        "visible": m.visible,
        "status_change_date": m.status_change_date.isoformat() if m.status_change_date else None,
        "created_by": m.created_by,
        "updated_by": m.updated_by,
        "created_at": m.created_at.isoformat() if m.created_at else None,
        "updated_at": m.updated_at.isoformat() if m.updated_at else None,
    }


@router.get("")
async def list_models(
    http_response: Response,
    team_id: str | None = None,
    user: CustomUser = Depends(get_current_user),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    db: AsyncSession = Depends(get_db),
    litellm_db: AsyncSession = Depends(get_litellm_db),
) -> dict:
    """List visible models and, for a team, recognise its grants even outside the catalog."""
    http_response.headers["Cache-Control"] = "private, no-store"
    is_admin = user.global_role == GlobalRole.SUPER_USER
    if team_id is not None:
        await get_team_access(user, team_id, litellm_db)
        await litellm_db.commit()
    # Get catalog entries from custom DB
    result = await db.execute(select(CustomModelCatalog).order_by(CustomModelCatalog.display_name))
    catalog = result.scalars().all()
    catalog_map = {m.model_name: _serialize_model(m) for m in catalog}
    await db.commit()  # Release the request connection before waiting for another inventory reader.

    # Only runtime metadata is shared; catalog visibility and team grants come from this request.
    try:
        litellm_models = await read_latency_inventory(db, litellm)
    except Exception as exc:
        logger.error("Failed to fetch LiteLLM model info", exc_info=True)
        if team_id is not None:
            raise HTTPException(status_code=503, detail="Team model groups are unavailable") from exc
        litellm_models = None

    response = {"models": merge_models(litellm_models, catalog_map, admin=is_admin, sanitize=_sanitize_litellm_info)}
    if team_id is not None:
        direct = await litellm_db.scalar(
            sa_text('SELECT models FROM "LiteLLM_TeamTable" WHERE team_id = :id'), {"id": team_id}
        )
        grants = set(direct or [])
        inherited = await _get_unified_access_groups(litellm_db, [team_id])
        for group in inherited.get(team_id, []):
            grants.update(group["models"])
        # Only name groups this team references. Their non-public member models stay out of the response.
        groups = access_groups_from_model_info(litellm_models)
        model_names = {row.get("model_name") for row in litellm_models}
        response["referenced_access_groups"] = sorted(grants.intersection(groups).difference(model_names))
    return response


@router.get("/catalog")
async def list_catalog(
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """List all catalog entries."""
    result = await db.execute(select(CustomModelCatalog).order_by(CustomModelCatalog.display_name))
    return {"catalog": [_serialize_model(m) for m in result.scalars().all()]}


@router.get("/catalog/history")
async def list_all_history(
    model_name: str | None = None,
    status_filter: str | None = None,
    changed_by: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    limit: int = 200,
    offset: int = 0,
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """List all status change history across all catalog entries."""
    query = select(CustomModelStatusHistory)

    # Non-admin: exclude history for hidden models
    if user.global_role != GlobalRole.SUPER_USER:
        visible_models_q = select(CustomModelCatalog.model_name).where(CustomModelCatalog.visible == True)  # noqa: E712
        query = query.where(CustomModelStatusHistory.model_name.in_(visible_models_q))

    if model_name:
        query = query.where(CustomModelStatusHistory.model_name.ilike(f"%{model_name}%"))
    if status_filter:
        query = query.where(CustomModelStatusHistory.new_status == status_filter)
    if changed_by:
        query = query.where(CustomModelStatusHistory.changed_by == changed_by)
    if date_from:
        query = query.where(CustomModelStatusHistory.changed_at >= date_from)
    if date_to:
        query = query.where(CustomModelStatusHistory.changed_at < date_to)

    # Total count for pagination
    count_query = select(sa_func.count()).select_from(query.subquery())
    total = (await db.execute(count_query)).scalar() or 0

    # Fetch page
    query = query.order_by(CustomModelStatusHistory.changed_at.desc()).offset(offset).limit(min(limit, 500))
    result = await db.execute(query)
    history = result.scalars().all()

    return {
        "history": [
            {
                "id": str(h.id),
                "catalog_id": str(h.catalog_id),
                "model_name": h.model_name,
                "previous_status": h.previous_status.value if h.previous_status else None,
                "new_status": h.new_status.value,
                "changed_by": h.changed_by,
                "comment": h.comment,
                "changed_at": h.changed_at.isoformat() if h.changed_at else None,
            }
            for h in history
        ],
        "total": total,
    }


@router.get("/catalog/history/summary")
async def history_summary(
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    bucket: str = "month",
    top_n: int = 5,
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Aggregated statistics for model status changes within a date range."""
    # Build shared WHERE conditions
    conditions = []
    if date_from:
        conditions.append(CustomModelStatusHistory.changed_at >= date_from)
    if date_to:
        conditions.append(CustomModelStatusHistory.changed_at < date_to)

    # a) Total changes
    total_q = select(sa_func.count()).where(*conditions).select_from(CustomModelStatusHistory)
    total_changes = (await db.execute(total_q)).scalar() or 0

    # b) Unique models
    unique_q = (
        select(sa_func.count(sa_func.distinct(CustomModelStatusHistory.model_name)))
        .where(*conditions)
        .select_from(CustomModelStatusHistory)
    )
    unique_models = (await db.execute(unique_q)).scalar() or 0

    # c) Changes grouped by new_status
    status_q = (
        select(
            CustomModelStatusHistory.new_status,
            sa_func.count().label("cnt"),
        )
        .where(*conditions)
        .group_by(CustomModelStatusHistory.new_status)
    )
    status_rows = (await db.execute(status_q)).all()
    to_status = {row.new_status.value: row.cnt for row in status_rows}

    # d) Time series (bucket-based trend)
    if bucket == "day":
        trunc_expr = sa_func.date_trunc("day", CustomModelStatusHistory.changed_at)
    else:
        trunc_expr = sa_func.date_trunc("month", CustomModelStatusHistory.changed_at)

    series_q = (
        select(
            trunc_expr.label("bucket"),
            sa_func.count().label("cnt"),
        )
        .where(*conditions)
        .group_by(sa_text("1"))
        .order_by(sa_text("1"))
    )
    series_rows = (await db.execute(series_q)).all()
    series = [
        {"bucket": row.bucket.isoformat() if row.bucket else None, "count": row.cnt}
        for row in series_rows
    ]

    # e) Transitions (from -> to status pairs)
    trans_q = (
        select(
            CustomModelStatusHistory.previous_status,
            CustomModelStatusHistory.new_status,
            sa_func.count().label("cnt"),
        )
        .where(*conditions)
        .group_by(
            CustomModelStatusHistory.previous_status,
            CustomModelStatusHistory.new_status,
        )
        .order_by(sa_func.count().desc())
    )
    trans_rows = (await db.execute(trans_q)).all()
    transitions = [
        {
            "from_status": row.previous_status.value if row.previous_status else None,
            "to_status": row.new_status.value,
            "count": row.cnt,
        }
        for row in trans_rows
    ]

    # f) Top N most changed models
    top_q = (
        select(
            CustomModelStatusHistory.model_name,
            sa_func.count().label("cnt"),
        )
        .where(*conditions)
        .group_by(CustomModelStatusHistory.model_name)
        .order_by(sa_func.count().desc())
        .limit(top_n)
    )
    top_rows = (await db.execute(top_q)).all()
    top_models = [{"model_name": row.model_name, "count": row.cnt} for row in top_rows]

    return {
        "total_changes": total_changes,
        "unique_models": unique_models,
        "to_status": to_status,
        "series": series,
        "transitions": transitions,
        "top_models": top_models,
    }

@router.post("/catalog", status_code=status.HTTP_201_CREATED)
async def create_catalog_entry(
    body: CreateModelCatalogEntry,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    """Create a new model catalog entry (Super User only).

    For LiteLLM-typed entries (is_external=False), model_name must match a
    deployment registered in LiteLLM so catalog and routing stay aligned by
    name. External entries skip this check (catalog-only docs for non-routed
    models such as offline tools or upcoming releases).
    """
    model_name = body.model_name.strip()
    if not model_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="model_name is required",
        )

    if not body.is_external:
        try:
            litellm_models = await litellm.get_model_info()
        except Exception:
            logger.exception("Failed to fetch LiteLLM models for catalog validation")
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="LiteLLM model list unavailable; cannot validate model_name",
            )
        litellm_names = {m.get("model_name") for m in litellm_models if m.get("model_name")}
        if model_name not in litellm_names:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Model '{model_name}' is not registered in LiteLLM. "
                "Register it in LiteLLM first, or mark this entry as external.",
            )

    # Check uniqueness
    existing = await db.execute(select(CustomModelCatalog).where(CustomModelCatalog.model_name == model_name))
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=f"Model '{model_name}' already exists in catalog"
        )

    entry = CustomModelCatalog(
        id=uuid.uuid4(),
        model_name=model_name,
        display_name=body.display_name,
        description=body.description,
        icon_url=body.icon_url,
        status=body.status,
        status_schedule=body.status_schedule,
        visible=body.visible,
        status_change_date=datetime.now() if body.status != ModelStatus.TESTING else None,
        created_by=user.user_id,
        updated_by=user.user_id,
    )
    db.add(entry)
    await db.flush()
    await db.refresh(entry)

    # Record initial status in history
    history = CustomModelStatusHistory(
        id=uuid.uuid4(),
        catalog_id=entry.id,
        model_name=entry.model_name,
        previous_status=None,
        new_status=entry.status,
        changed_by=user.user_id,
    )
    db.add(history)

    return _serialize_model(entry)


@router.put("/catalog/{catalog_id}")
async def update_catalog_entry(
    catalog_id: str,
    body: UpdateModelCatalogEntry,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Update a model catalog entry (Super User only)."""
    result = await db.execute(
        select(CustomModelCatalog).where(CustomModelCatalog.id == uuid.UUID(catalog_id)).with_for_update()
    )
    entry = result.scalar_one_or_none()
    if not entry:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Catalog entry not found")

    update_data = body.model_dump(exclude_unset=True)

    # Track status changes with history
    previous_status = entry.status
    status_changed = "status" in update_data and update_data["status"] != entry.status
    if status_changed:
        entry.status_change_date = datetime.now()

    for field, value in update_data.items():
        setattr(entry, field, value)

    entry.updated_by = user.user_id
    await db.flush()

    # Record status change in history
    if status_changed:
        history = CustomModelStatusHistory(
            id=uuid.uuid4(),
            catalog_id=entry.id,
            model_name=entry.model_name,
            previous_status=previous_status,
            new_status=entry.status,
            changed_by=user.user_id,
        )
        db.add(history)
        await db.flush()

    await db.refresh(entry)

    return _serialize_model(entry)


@router.delete("/catalog/{catalog_id}")
async def delete_catalog_entry(
    catalog_id: str,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Delete a model catalog entry (Super User only)."""
    result = await db.execute(select(CustomModelCatalog).where(CustomModelCatalog.id == uuid.UUID(catalog_id)))
    entry = result.scalar_one_or_none()
    if not entry:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Catalog entry not found")

    await db.delete(entry)

    return {"deleted": True, "model_name": entry.model_name}


@router.get("/catalog/{catalog_id}/history")
async def get_catalog_history(
    catalog_id: str,
    user: CustomUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Get status change history for a catalog entry."""
    # Verify catalog entry exists
    result = await db.execute(select(CustomModelCatalog).where(CustomModelCatalog.id == uuid.UUID(catalog_id)))
    if not result.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Catalog entry not found")

    # Fetch history ordered by newest first
    history_result = await db.execute(
        select(CustomModelStatusHistory)
        .where(CustomModelStatusHistory.catalog_id == uuid.UUID(catalog_id))
        .order_by(CustomModelStatusHistory.changed_at.desc())
    )
    history = history_result.scalars().all()

    return {
        "history": [
            {
                "id": str(h.id),
                "catalog_id": str(h.catalog_id),
                "model_name": h.model_name,
                "previous_status": h.previous_status.value if h.previous_status else None,
                "new_status": h.new_status.value,
                "changed_by": h.changed_by,
                "comment": h.comment,
                "changed_at": h.changed_at.isoformat() if h.changed_at else None,
            }
            for h in history
        ]
    }


async def _read_model_latency(model_name, response, user, litellm, db, *, history=False):
    response.headers["Cache-Control"] = "private, no-store"
    access = select(latency_config_revision())
    if user.global_role != GlobalRole.SUPER_USER:
        access = access.where(CustomModelCatalog.model_name == model_name, CustomModelCatalog.visible.is_(True))
    config_epoch = await db.scalar(access)
    if config_epoch is None:
        raise HTTPException(404, "Model not found")
    try:
        return await model_live_latency(db, litellm, model_name, history=history, config_epoch=config_epoch)
    except httpx.HTTPError:
        raise HTTPException(503, "Model routing information unavailable") from None


@router.get("/{model_name:path}/live-latency")
async def live_latency(
    model_name: str, response: Response, user: CustomUser = Depends(get_current_user),
    litellm: LiteLLMClient = Depends(get_litellm_client), db: AsyncSession = Depends(get_db),
) -> dict:
    return await _read_model_latency(model_name, response, user, litellm, db)


@router.get("/{model_name:path}/live-latency/history")
async def latency_history(
    model_name: str, response: Response, user: CustomUser = Depends(get_current_user),
    litellm: LiteLLMClient = Depends(get_litellm_client), db: AsyncSession = Depends(get_db),
) -> dict:
    return await _read_model_latency(model_name, response, user, litellm, db, history=True)


@router.get("/{model_name:path}/summary")
async def model_summary(
    model_name: str,
    response: Response,
    user: CustomUser = Depends(get_current_user),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Read-only aggregated model info for the model detail page.

    Bundles metadata (context window, max tokens, base pricing), the
    time-of-day cost schedule, and the latest succeeded performance &
    accuracy benchmark runs. Pricing is read-only here — editing the
    schedule/catalog stays on the admin-only management endpoints.
    """
    response.headers["Cache-Control"] = "private, no-store"
    is_admin = user.global_role == GlobalRole.SUPER_USER

    result = await db.execute(select(CustomModelCatalog).where(CustomModelCatalog.model_name == model_name))
    catalog = result.scalar_one_or_none()

    # Visibility: non-admins only see catalogued, visible models (mirrors list_models).
    if not is_admin and (catalog is None or catalog.visible is False):
        raise HTTPException(status_code=404, detail="Model not found")

    catalog_fields = _serialize_model(catalog) if catalog else None
    await db.commit()
    now = time.time()
    scope = {
        "kind": "public-model-summary", "model": model_name,
        "inventory": inventory_source(litellm), "timezone": settings.schedule_timezone,
    }
    data = await cached_latency(
        db, scope=scope, history=False, now=now, load=lambda: _summary_snapshot(db, litellm, model_name, now),
    )
    # Benchmark params and results can contain user-provided data. Only their IDs are shared.
    metrics = {"performance": None, "accuracy": None}
    run_ids = data["run_ids"]
    if run_ids:
        run = CustomBenchmarkRun
        for r in await db.execute(
            select(run.kind, run.tool, run.result, run.params, run.finished_at).where(
                run.id.in_(run_ids), run.model_name == model_name, run.status == "succeeded",
            )
        ):
            metrics[r.kind] = {
                "tool": r.tool, "result": r.result, "params": r.params,
                "finished_at": r.finished_at.isoformat() if r.finished_at else None,
            }
    # Not from the shared cache: it says who answers from now on.
    rule = await rule_of(db, model_name)
    answers = rule and {"text": rule.text_steps, "media": rule.media_steps}
    if rule:
        try:
            served = {row.get("model_name") for row in await read_latency_inventory(db, litellm, now=now)}
            answers = in_effect(model_name, **answers, served=served)
        except (httpx.HTTPError, ValueError):
            logger.warning("LiteLLM did not list its models: the rule for the input is shown as it was saved")
    if answers:
        answers |= {"count_on_server": rule.count_on_server}
    return {
        "model_name": model_name, "catalog": catalog_fields, **data["runtime"], **metrics,
        "input_rule": answers,
    }


async def _summary_snapshot(db, litellm, model_name, now):
    litellm_info = None
    deployment_prices = []
    try:
        for lm in await read_latency_inventory(db, litellm, now=now):
            if lm.get("model_name") != model_name:
                continue
            # A name may group config-file and editable database deployments.
            runtime = _sanitize_litellm_info(lm)
            info = runtime["model_info"]
            deployment_prices.append({key: info.get(key) for key in ("id", *BASE_PRICE_FIELDS)})
            if litellm_info is None or (
                litellm_info["model_info"].get("db_model") is False and info.get("db_model") is not False
            ):
                litellm_info = runtime
    except Exception:
        logger.error("Failed to fetch LiteLLM model info for %s", model_name, exc_info=True)

    sched_result = await db.execute(
        select(CustomModelCostSchedule)
        .where(
            CustomModelCostSchedule.model_name == model_name,
            CustomModelCostSchedule.enabled.is_(True),
        )
        .order_by(CustomModelCostSchedule.priority.desc())
    )
    cost_schedule = [
        {
            "days_of_week": s.days_of_week,
            "hour_start_local": s.hour_start_local,
            "hour_end_local": s.hour_end_local,
            "input_cost_per_token": s.input_cost_per_token,
            "output_cost_per_token": s.output_cost_per_token,
            "cache_read_cost_per_token": s.cache_read_cost_per_token,
            "priority": s.priority,
        }
        for s in sched_result.scalars().all()
    ]

    run = CustomBenchmarkRun
    latest_ids = await db.scalars(
        select(run.id).where(
            run.model_name == model_name, run.status == "succeeded", run.kind.in_(("performance", "accuracy")),
        ).distinct(run.kind).order_by(run.kind, run.finished_at.desc(), run.id.desc())
    )

    runtime = {
        "litellm_info": litellm_info,
        "deployment_prices": deployment_prices,
        "schedule_timezone": settings.schedule_timezone,
        "cost_schedule": cost_schedule,
    }
    ids = [str(run_id) for run_id in latest_ids]
    await db.commit()
    return {"runtime": runtime, "run_ids": ids}


# ─── Per-model cost schedule (time-of-day pricing) ──────────────


def _serialize_cost_schedule(r: CustomModelCostSchedule) -> dict:
    return {
        "id": str(r.id),
        "model_name": r.model_name,
        "days_of_week": list(r.days_of_week),
        "hour_start_local": r.hour_start_local,
        "hour_end_local": r.hour_end_local,
        "timezone": settings.schedule_timezone,
        "input_cost_per_token": r.input_cost_per_token,
        "output_cost_per_token": r.output_cost_per_token,
        "cache_read_cost_per_token": r.cache_read_cost_per_token,
        "priority": r.priority,
        "enabled": r.enabled,
        "created_by": r.created_by,
        "updated_by": r.updated_by,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "updated_at": r.updated_at.isoformat() if r.updated_at else None,
    }


class CostScheduleRequest(BaseModel):
    days_of_week: list[int]  # 1..7 ISO weekdays (in the schedule timezone)
    hour_start_local: int  # 0..23, local wall-clock hour
    hour_end_local: int  # 1..24; <= start means day-spanning
    input_cost_per_token: float = Field(ge=0, allow_inf_nan=False)
    output_cost_per_token: float = Field(ge=0, allow_inf_nan=False)
    cache_read_cost_per_token: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    priority: int = 0
    enabled: bool = True


def _validated_schedule_values(body: CostScheduleRequest) -> dict:
    if not body.days_of_week or any(d < 1 or d > 7 for d in body.days_of_week):
        raise HTTPException(status_code=400, detail="days_of_week must be non-empty ints in 1..7")
    if body.hour_start_local < 0 or body.hour_start_local > 23:
        raise HTTPException(status_code=400, detail="hour_start_local must be in 0..23")
    if body.hour_end_local < 1 or body.hour_end_local > 24:
        raise HTTPException(status_code=400, detail="hour_end_local must be in 1..24")
    if body.hour_start_local == body.hour_end_local:
        raise HTTPException(status_code=400, detail="hour_start_local and hour_end_local must differ")
    return {**body.model_dump(), "days_of_week": sorted(set(body.days_of_week))}


@router.get("/{model_name:path}/cost-schedule")
async def list_cost_schedule(
    model_name: str,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """List time-of-day cost rules for a model."""
    result = await db.execute(
        select(CustomModelCostSchedule)
        .where(CustomModelCostSchedule.model_name == model_name)
        .order_by(CustomModelCostSchedule.priority.desc(), CustomModelCostSchedule.created_at)
    )
    return {"model_name": model_name, "rules": [_serialize_cost_schedule(r) for r in result.scalars().all()]}


@router.post("/{model_name:path}/cost-schedule", status_code=status.HTTP_201_CREATED)
async def create_cost_schedule(
    model_name: str,
    body: CostScheduleRequest,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Create a cost schedule rule for a model (Super User only)."""
    rule = CustomModelCostSchedule(
        id=uuid.uuid4(),
        model_name=model_name,
        **_validated_schedule_values(body),
        created_by=user.user_id,
        updated_by=user.user_id,
    )
    db.add(rule)
    await db.flush()
    await db.refresh(rule)
    return _serialize_cost_schedule(rule)


@router.put("/cost-schedule/{rule_id}")
async def update_cost_schedule(
    rule_id: str,
    body: CostScheduleRequest,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Update a cost schedule rule (Super User only)."""
    values = _validated_schedule_values(body)
    rule = await db.get(CustomModelCostSchedule, uuid.UUID(rule_id))
    if not rule:
        raise HTTPException(status_code=404, detail="Rule not found")
    for field, value in values.items():
        setattr(rule, field, value)
    rule.updated_by = user.user_id
    await db.flush()
    await db.refresh(rule)
    return _serialize_cost_schedule(rule)


@router.delete("/cost-schedule/{rule_id}")
async def delete_cost_schedule(
    rule_id: str,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Delete a cost schedule rule (Super User only)."""
    rule = await db.get(CustomModelCostSchedule, uuid.UUID(rule_id))
    if not rule:
        raise HTTPException(status_code=404, detail="Rule not found")
    await db.delete(rule)
    return {"deleted": True, "id": rule_id}

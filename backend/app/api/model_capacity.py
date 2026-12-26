"""What a model can take, for a super admin: measured, recorded, and as they decide.

Nothing here refuses a call. The values are saved for the limit of a whole model that comes later.
"""

import logging
import math
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.model_demand import capacities
from app.auth.deps import require_super_user
from app.clients.litellm import LiteLLMClient, get_litellm_client
from app.db.models.custom_model_capacity import CustomModelCapacity as Capacity
from app.db.models.custom_user import CustomUser
from app.db.session import get_db
from app.services.model_load import RATES, TARGETS, Minute, by_hour, recorded, what_if
from app.services.model_minutes import collected_until, read_minutes

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin/model-capacity", tags=["model-capacity"])

PERIODS = (1, 3, 7, 14, 30)
FIRST_TOKEN = 5
RESERVE = 0.2  # of a measured value, for what a test does not show


def _one_of(allowed: tuple[int, ...]) -> Callable[[int], int]:
    def check(value: int) -> int:
        if value not in allowed:
            raise ValueError(f"must be one of {', '.join(map(str, allowed))}")
        return value

    return check


Name = Annotated[str, Field(min_length=1, max_length=256)]
Target = Annotated[int, AfterValidator(_one_of(TARGETS))]
Days = Annotated[int, AfterValidator(_one_of(PERIODS))]
Limit = Annotated[int, Field(ge=1, lt=10**12)]


# ─── Names on the same servers ────────────────────────────────


def _sharing(connections: list[dict], model: str) -> tuple[list[str], list[str]]:
    """The names routed to exactly the servers of this one, itself among them, and those that share only some."""
    servers = defaultdict(set)
    for row in connections:
        params = row.get("litellm_params") or {}
        if name := row.get("model_name"):
            address = (params.get("api_base") or "").rstrip("/")
            # Without an address there is no telling whether two names mean the same server.
            servers[name].add((address, params.get("model")) if address else name)
    mine = servers.get(model, {model})
    same = {name for name, its in servers.items() if its == mine} | {model}
    return sorted(same), sorted(name for name, its in servers.items() if its & mine and name not in same)


async def _connections(litellm: LiteLLMClient) -> list[dict] | None:
    try:
        return await litellm.get_model_info()
    except Exception as exc:
        logger.warning("LiteLLM did not list its models: %s", type(exc).__name__)
        return None


# ─── Reading ──────────────────────────────────────────────────


async def _stored(db: AsyncSession, names: list[str]) -> dict | None:
    """What was saved last for one of these names. A name that came to these servers later has other values or none."""
    values = [getattr(Capacity, field) for field in (*RATES, "first_token")]
    found = await db.execute(
        select(*values, Capacity.updated_by, Capacity.updated_at)
        .where(Capacity.model.in_(names))
        .order_by(Capacity.updated_at.desc())
    )
    rows = found.mappings().all()
    if not rows:
        return None
    set_by_name = {tuple(row[value.key] for value in values) for row in rows}
    everywhere = len(rows) == len(names) and len(set_by_name) == 1
    return {**rows[0], "everywhere": everywhere}


async def _measured(db: AsyncSession, litellm: LiteLLMClient, model: str) -> dict | None:
    """The newest measurement that still fits the deployment behind this name, with the reserve taken off."""
    offset = 0
    while offset is not None:
        try:
            items, offset = await capacities(db, litellm, offset=offset)
        except HTTPException:
            return None
        for item in items:
            if model in item["aliases"]:
                scaling = item["scaling"]
                return {
                    "run_id": item["id"],
                    "measured_at": item["created_at"],
                    "rates": {k: max(1, math.floor(round(item["rates"][k] * (1 - RESERVE), 6))) for k in RATES},
                    "scaling": scaling and {k: scaling[k] for k in ("measured_replicas", "replicas")},
                }
    return None


async def _minutes(db: AsyncSession, names: list[str], until: datetime | None, days: int, target: int) -> list[Minute]:
    return await read_minutes(db, names, until - timedelta(days=days), until, target) if until else []


@router.get("")
async def read(
    model: Annotated[Name, Query()],
    days: Annotated[Days, Query()] = 14,
    first_token: Annotated[Target | None, Query()] = None,
    _admin: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    connections = await _connections(litellm)
    names, partly_shared = _sharing(connections or [], model)
    stored = await _stored(db, names)
    target = first_token or (stored["first_token"] if stored else FIRST_TOKEN)
    until = await collected_until(db)
    minutes = await _minutes(db, names, until, days, target)
    found = recorded(minutes)
    return {
        "names": names,
        "partly_shared": partly_shared,
        "names_known": connections is not None,
        "stored": stored,
        "measured": None if connections is None else await _measured(db, litellm, model),
        "until": until,
        "days": days,
        "first_token": target,
        "recorded": {
            "state": found.state,
            "met": found.met,
            "rates": dict(zip(RATES, found.rates)) if found.rates else None,
            "gap": found.gap._asdict() if found.gap else None,
        },
        "hours": [hour._asdict() for hour in by_hour(minutes)],
    }


@router.get("/what-if")
async def read_what_if(
    name: Annotated[list[Name], Query(min_length=1, max_length=100)],
    days: Annotated[Days, Query()] = 14,
    first_token: Annotated[Target, Query()] = FIRST_TOKEN,
    rpm: Annotated[Limit | None, Query()] = None,
    input_tpm: Annotated[Limit | None, Query()] = None,
    output_tpm: Annotated[Limit | None, Query()] = None,
    _admin: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """What these values would have refused. Apart from the rest because the screen asks again at every change."""
    minutes = await _minutes(db, name, await collected_until(db), days, first_token)
    return what_if(minutes, (rpm, input_tpm, output_tpm))._asdict()


# ─── Saving ───────────────────────────────────────────────────


class Values(BaseModel):
    rpm: Limit | None = None
    input_tpm: Limit | None = None
    output_tpm: Limit | None = None
    first_token: Target


@router.put("")
async def save(
    model: Annotated[Name, Query()],
    body: Values,
    admin: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    connections = await _connections(litellm)
    if connections is None:
        # Saved for one name only, two names on one server would each be allowed all of it.
        raise HTTPException(502, "LiteLLM did not say which names share the servers of this model. Try again later")
    names, _ = _sharing(connections, model)
    if any(getattr(body, rate) for rate in RATES):
        values = {**body.model_dump(), "updated_by": admin.user_id, "updated_at": func.now()}
        await db.execute(
            insert(Capacity)
            .values([{"model": name, **values} for name in names])
            .on_conflict_do_update(index_elements=[Capacity.model], set_=values)
        )
    else:
        await db.execute(delete(Capacity).where(Capacity.model.in_(names)))
    await db.commit()
    return {"names": names, "stored": await _stored(db, names)}

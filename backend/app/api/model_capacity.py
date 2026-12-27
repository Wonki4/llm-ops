"""What a model can take, for a super admin: measured, recorded, and as they decide.

Where one deployment is behind the name, all of it is for one replica, so that it stays right when their
number changes. Otherwise it is for the whole model.

Nothing here refuses a call. The values are saved for the limit of a whole model that comes later.
"""

import logging
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Annotated, Literal, NamedTuple
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AfterValidator, BaseModel, Field, TypeAdapter
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import require_super_user
from app.clients.litellm import LiteLLMClient, get_litellm_client
from app.db.models.custom_model_capacity import CustomModelCapacity as Capacity
from app.db.models.custom_model_deployment import CustomModelDeployment as Deployment
from app.db.models.custom_user import CustomUser
from app.db.session import get_db
from app.services.deployment_capacity import live_deployments, measured_counts
from app.services.litellm_registration import names_routed_to
from app.services.llmd_stacks import router_bases
from app.services.measured_value import ALL_CACHED, basis_of, fitting_run, value_of
from app.services.model_load import (
    RATES,
    TARGETS,
    Counted,
    Minute,
    Shape,
    by_hour,
    minutes_of,
    recorded,
    shape_of,
    what_if,
)
from app.services.model_minutes import collected_until, read_minutes
from app.services.replica_history import known_since, read_spans, ready_counts, sets, units_of

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin/model-capacity", tags=["model-capacity"])

PERIODS = (1, 3, 7, 14, 30)
FIRST_TOKEN = 5
# Calls this many times as long as the measured ones are told, once there are enough to know.
MUCH_LONGER, MUCH_SHORTER = 1.25, 0.5
ENOUGH_CALLS = 100


def _one_of(allowed: tuple[int, ...]) -> Callable[[int], int]:
    def check(value: int) -> int:
        if value not in allowed:
            raise ValueError(f"must be one of {', '.join(map(str, allowed))}")
        return value

    return check


def _pools(basis: dict[str, int]) -> dict[str, int]:
    if basis.keys() not in ({"aggregated"}, {"prefill", "decode"}):
        raise ValueError("must be the replicas of aggregated, or of prefill and decode")
    return basis


Name = Annotated[str, Field(min_length=1, max_length=256)]
Target = Annotated[int, AfterValidator(_one_of(TARGETS))]
Days = Annotated[int, AfterValidator(_one_of(PERIODS))]
Limit = Annotated[int, Field(ge=1, lt=10**12)]
Basis = Annotated[
    dict[Literal["aggregated", "prefill", "decode"], Annotated[int, Field(ge=1, lt=10**6)]], AfterValidator(_pools)
]
BasisInQuery = Annotated[str, AfterValidator(TypeAdapter(Basis).validate_json)]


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
    values = [getattr(Capacity, field) for field in (*RATES, "first_token", "basis", "deployment_id")]
    found = await db.execute(
        select(*values, Capacity.updated_by, Capacity.updated_at)
        .where(Capacity.model.in_(names))
        .order_by(Capacity.updated_at.desc())
    )
    rows = found.mappings().all()
    if not rows:
        return None
    same = all(row[value.key] == rows[0][value.key] for row in rows for value in values)
    return {**rows[0], "everywhere": same and len(rows) == len(names)}


# ─── What is behind the name ──────────────────────────────────


class Behind(NamedTuple):
    """The only deployment behind a name, and the replicas its values are for. All None for a whole model."""

    deployment: Deployment | None = None
    basis: dict[str, int] | None = None
    run: object = None  # the validation that fits it


async def _led_to(db: AsyncSession, connections: list[dict], model: str) -> list[Deployment]:
    """The deployments that every connection of this name leads to."""
    deployments = await live_deployments(db)
    routers = await router_bases(db, deployments)
    found = []
    for dep in deployments:
        try:
            if model in names_routed_to(dep, connections, routers.get(dep.id)):
                found.append(dep)
        except Exception as exc:
            # A row from before its settings were checked. It must not take the tab from every other model.
            logger.warning("The registration of deployment %s cannot be worked out: %s", dep.model_name, exc)
    return found


async def _behind(db: AsyncSession, connections: list[dict] | None, model: str, stored: dict | None) -> Behind:
    if connections is None:
        # Nobody knows where the name leads now. The saved value goes on meaning what it meant.
        found = [await db.get(Deployment, stored["deployment_id"])] if stored and stored["basis"] else [None]
    else:
        found = await _led_to(db, connections, model)
    if len(found) != 1 or found[0] is None:
        return Behind()
    [dep] = found
    run = await fitting_run(db, dep)
    return Behind(dep, basis_of(dep, stored and stored["basis"], run and measured_counts(run)), run)


class Period(NamedTuple):
    counted: list[Counted]  # as the log has it
    minutes: list[Minute]  # of those, the ones that can be used, for one replica
    input_known: bool
    without_replicas: int = 0  # minutes with calls and nothing to answer them


async def _period(
    db: AsyncSession, names: list[str], until: datetime | None, days: int, target: int,
    deployment_id: UUID | None, basis: dict[str, int] | None,
) -> Period:  # fmt: skip
    if until is None:
        return Period([], [], True)
    start = until - timedelta(days=days)
    counted = await read_minutes(db, names, start, until, target)
    if basis is None:
        return Period(counted, minutes_of(counted), True)
    shape = shape_of(counted)
    known = "aggregated" in basis or shape is None or shape.cached < ALL_CACHED
    units = units_of(await read_spans(db, deployment_id, start, until), basis, [row.at for row in counted])
    idle = sum(units.get(row.at) == 0 for row in counted)
    return Period(counted, minutes_of(counted, units, known), known, idle)


def _measured(run, basis: dict[str, int], input_known: bool, now: Shape | None) -> dict:
    value = value_of(run, basis, input_known)
    times = None
    if now and value["shape"] and now.requests >= ENOUGH_CALLS:
        times = now.input_tokens / value["shape"]["input_tokens"]
    return {**value, "input_times": times if times and not MUCH_SHORTER <= times <= MUCH_LONGER else None}


def _shown(rates: tuple[int, int, int], input_known: bool) -> dict:
    return {**dict(zip(RATES, rates)), **({} if input_known else {"input_tpm": None})}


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
    dep, basis, run = await _behind(db, connections, model, stored)
    counted, minutes, input_known, idle = await _period(db, names, until, days, target, dep and dep.id, basis)
    found = recorded(minutes)
    used = {minute.at for minute in minutes}
    shape = shape_of([row for row in counted if row.at in used])
    left_out = len(counted) - len(minutes) - idle
    since = await known_since(db, dep.id) if dep and left_out else None
    return {
        "names": names,
        "partly_shared": partly_shared,
        "names_known": connections is not None,
        "basis": basis,
        "deployment": dep and {"id": dep.id, "name": dep.model_name, "ready": ready_counts(dep)},
        "running": dep and sets(ready_counts(dep), basis),
        "stored": stored,
        "measured": run and _measured(run, basis, input_known, shape_of(counted)),
        "until": until,
        "days": days,
        "first_token": target,
        "input_known": input_known,
        # When the replicas began to be written down, if there are calls from before.
        "since": since if since and counted[0].at < since else None,
        "left_out": left_out,
        "without_replicas": idle,
        "recorded": {
            "state": found.state,
            "met": found.met,
            "rates": _shown(found.rates, input_known) if found.rates else None,
            "gap": found.gap._asdict() if found.gap else None,
            "shape": shape and {**shape._asdict(), "cached": shape.cached if input_known else None},
        },
        "hours": [hour._asdict() for hour in by_hour(minutes)],
    }


@router.get("/what-if")
async def read_what_if(
    name: Annotated[list[Name], Query(min_length=1, max_length=100)],
    deployment: Annotated[UUID | None, Query()] = None,
    basis: Annotated[BasisInQuery | None, Query()] = None,
    days: Annotated[Days, Query()] = 14,
    first_token: Annotated[Target, Query()] = FIRST_TOKEN,
    rpm: Annotated[Limit | None, Query()] = None,
    input_tpm: Annotated[Limit | None, Query()] = None,
    output_tpm: Annotated[Limit | None, Query()] = None,
    _admin: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """What these values would have refused. Apart from the rest because the screen asks again at every change."""
    if (deployment is None) != (basis is None):
        raise HTTPException(422, "Send the deployment and the basis together, or neither for the whole model")
    until = await collected_until(db)
    period = await _period(db, name, until, days, first_token, deployment, basis)
    return what_if(period.minutes, (rpm, input_tpm, output_tpm))._asdict()


# ─── Saving ───────────────────────────────────────────────────


class Values(BaseModel):
    rpm: Limit | None = None
    input_tpm: Limit | None = None
    output_tpm: Limit | None = None
    first_token: Target
    # As the page showed them.
    deployment: UUID | None = None
    basis: Basis | None = None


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
    dep, basis, _ = await _behind(db, connections, model, await _stored(db, names))
    if (dep and dep.id, basis) != (body.deployment, body.basis):
        # A value for one replica would be saved as that of the whole model, or the other way round.
        raise HTTPException(
            409,
            "The deployment behind this model has changed since you opened the page. Reload it and check the values",
        )
    if any(getattr(body, rate) for rate in RATES):
        values = {
            **body.model_dump(exclude={"deployment"}),
            "deployment_id": body.deployment,
            "updated_by": admin.user_id,
            "updated_at": func.now(),
        }
        await db.execute(
            insert(Capacity)
            .values([{"model": name, **values} for name in names])
            .on_conflict_do_update(index_elements=[Capacity.model], set_=values)
        )
    else:
        await db.execute(delete(Capacity).where(Capacity.model.in_(names)))
    await db.commit()
    return {"names": names, "stored": await _stored(db, names)}

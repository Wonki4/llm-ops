"""Budgets and limits where the subject is: a person, a team, its members, a key, an access group, the defaults.

A team's admins set the values of its members. Everything else is for super users. The team
always comes from the path, never from what is sent.
"""

from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import get_current_user, require_super_user
from app.auth.permissions import require_team_admin
from app.clients.litellm import LiteLLMClient, get_litellm_client
from app.db.models.custom_user import CustomUser, GlobalRole
from app.db.session import get_db, get_litellm_db
from app.services.access_group_settings import GROUP, groups_kept_here
from app.services.litellm_totals import NO_BUDGET
from app.services.model_budgets import Subject
from app.services.own_limits import list_members, list_own
from app.services.people_budgets import count_people, list_people
from app.services.personal_access import access_groups_from_model_info
from app.services.personal_key_rates import count_in_both, only_in_gateway, read_status
from app.services.personal_raises import drop_raises
from app.services.subject_limits import Change, models_served, raise_budgets, read_table, save_rows

router = APIRouter(tags=["subject-limits"])

Scope = Literal["user", "team", "team_user", "key"]
KeyHash = Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")]


class Changes(BaseModel):
    rows: list[Change] = Field(min_length=1, max_length=1000)


class _Raised(BaseModel):
    model: str = Field(min_length=1, max_length=256)
    budget: Decimal = Field(gt=0, lt=NO_BUDGET, decimal_places=2)


class Raises(BaseModel):
    rows: list[_Raised] = Field(min_length=1, max_length=1000)

    @field_validator("rows")
    @classmethod
    def _once_each(cls, rows: list[_Raised]) -> list[_Raised]:
        if len({row.model for row in rows}) < len(rows):
            raise ValueError("the same model is given twice")
        return rows


class _Tables:
    """What every route needs to read or save a table."""

    def __init__(
        self,
        user: CustomUser = Depends(get_current_user),
        db: AsyncSession = Depends(get_db),
        litellm_db: AsyncSession = Depends(get_litellm_db),
        litellm: LiteLLMClient = Depends(get_litellm_client),
    ):
        self.user, self.db, self.litellm_db, self.litellm = user, db, litellm_db, litellm

    async def read(self, subject: Subject, *, editable: bool = True) -> dict:
        table = await read_table(self.db, self.litellm_db, self.litellm, subject, editable=editable)
        if table is None:
            raise HTTPException(status_code=404, detail="Not found in LiteLLM")
        return table

    async def save(self, subject: Subject, changes: Changes, email: str | None = None) -> dict:
        who = self.user.user_id
        await save_rows(self.db, self.litellm_db, self.litellm, subject, changes.rows, by=who, email=email)
        return await self.read(subject)

    async def person(self, user_id: str) -> tuple[Subject, str | None]:
        """A person by their id here or in LiteLLM, and their email address."""
        found = (
            await self.db.execute(
                text(
                    "SELECT coalesce(litellm_user_id, user_id) AS id, email FROM custom_users "
                    "WHERE user_id = :id OR litellm_user_id = :id ORDER BY user_id = :id DESC LIMIT 1"
                ),
                {"id": user_id},
            )
        ).first()
        if found:
            return Subject("user", user_id=found.id), found.email
        known = await self.litellm_db.scalar(
            text('SELECT 1 FROM "LiteLLM_UserTable" WHERE user_id = :id'), {"id": user_id}
        )
        if known is None:
            raise HTTPException(status_code=404, detail="User not found")
        return Subject("user", user_id=user_id), None

    async def group(self, name: str) -> Subject:
        """An access group. With its last model LiteLLM forgets it, while its values are still here."""
        served = await models_served(self.litellm, fresh=True)
        in_litellm = access_groups_from_model_info(served.deployments)
        if name not in in_litellm and name not in await groups_kept_here(self.db):
            raise HTTPException(status_code=404, detail="Access group not found")
        return Subject(GROUP, name)


async def _team_admin(team_id: str, tables: Annotated[_Tables, Depends()]) -> _Tables:
    await require_team_admin(tables.user, team_id, tables.litellm_db)
    return tables


async def _super_user(tables: Annotated[_Tables, Depends()], _: CustomUser = Depends(require_super_user)) -> _Tables:
    return tables


OfTeam = Annotated[_Tables, Depends(_team_admin)]
OfAdmin = Annotated[_Tables, Depends(_super_user)]


# ─── In a team ────────────────────────────────────────────────


@router.get("/api/teams/{team_id}/limits/team")
async def read_team(team_id: str, tables: OfTeam) -> dict:
    return await tables.read(Subject("team", team_id), editable=tables.user.global_role == GlobalRole.SUPER_USER)


@router.put("/api/teams/{team_id}/limits/team")
async def save_team(team_id: str, body: Changes, tables: OfAdmin) -> dict:
    return await tables.save(Subject("team", team_id), body)


@router.get("/api/teams/{team_id}/limits/each-member")
async def read_each_member(team_id: str, tables: OfTeam) -> dict:
    return await tables.read(Subject("team_user", team_id))


@router.put("/api/teams/{team_id}/limits/each-member")
async def save_each_member(team_id: str, body: Changes, tables: OfTeam) -> dict:
    return await tables.save(Subject("team_user", team_id), body)


@router.get("/api/teams/{team_id}/limits/members")
async def read_members(
    team_id: str,
    tables: OfTeam,
    search: str = Query("", max_length=128),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> dict:
    """The members with values of their own."""
    found = await list_members(tables.db, tables.litellm_db, team_id, search.strip(), page, page_size)
    if found is None:
        raise HTTPException(status_code=404, detail="Not found in LiteLLM")
    return found


@router.get("/api/teams/{team_id}/limits/members/{user_id}")
async def read_member(team_id: str, user_id: str, tables: OfTeam) -> dict:
    return await tables.read(Subject("team_user", team_id, user_id))


@router.put("/api/teams/{team_id}/limits/members/{user_id}")
async def save_member(team_id: str, user_id: str, body: Changes, tables: OfTeam) -> dict:
    return await tables.save(Subject("team_user", team_id, user_id), body)


# ─── For super users ──────────────────────────────────────────


@router.get("/api/admin/limits/users/{user_id}")
async def read_person(user_id: str, tables: OfAdmin) -> dict:
    subject, _ = await tables.person(user_id)
    return await tables.read(subject)


@router.put("/api/admin/limits/users/{user_id}")
async def save_person(user_id: str, body: Changes, tables: OfAdmin) -> dict:
    subject, email = await tables.person(user_id)
    return await tables.save(subject, body, email)


@router.put("/api/admin/limits/users/{user_id}/raise")
async def raise_person(user_id: str, body: Raises, tables: OfAdmin) -> dict:
    """More until the period of the budget ends. What applies to the person stays, and counts again after that."""
    person, _ = await tables.person(user_id)
    amounts = {row.model: row.budget for row in body.rows}
    await raise_budgets(tables.db, tables.litellm_db, person.user_id, amounts, by=tables.user.user_id)
    await tables.db.commit()
    return await tables.read(person)


@router.delete("/api/admin/limits/users/{user_id}/raise")
async def end_raise_of_person(
    user_id: str, tables: OfAdmin, model: str | None = Query(None, min_length=1, max_length=256)
) -> dict:
    """End what is raised on one model, or everything."""
    person, _ = await tables.person(user_id)
    await drop_raises(tables.db, person.user_id, None if model is None else [model])
    await tables.db.commit()
    return await tables.read(person)


@router.get("/api/admin/limits/keys/{key_hash}")
async def read_key(key_hash: KeyHash, tables: OfAdmin) -> dict:
    return await tables.read(Subject("key", key_hash=key_hash))


@router.put("/api/admin/limits/keys/{key_hash}")
async def save_key(key_hash: KeyHash, body: Changes, tables: OfAdmin) -> dict:
    return await tables.save(Subject("key", key_hash=key_hash), body)


@router.get("/api/admin/limits/groups/{group}")
async def read_group(group: str, tables: OfAdmin) -> dict:
    return await tables.read(await tables.group(group))


@router.put("/api/admin/limits/groups/{group}")
async def save_group(group: str, body: Changes, tables: OfAdmin) -> dict:
    return await tables.save(await tables.group(group), body)


@router.get("/api/admin/limits/defaults/{scope}")
async def read_default(scope: Scope, tables: OfAdmin) -> dict:
    return await tables.read(Subject(scope))


@router.put("/api/admin/limits/defaults/{scope}")
async def save_default(scope: Scope, body: Changes, tables: OfAdmin) -> dict:
    return await tables.save(Subject(scope), body)


@router.get("/api/admin/limits/people")
async def read_people(
    tables: OfAdmin,
    state: Literal["near", "used_up", "own"] | None = None,
    group: str = Query("", max_length=256),
    search: str = Query("", max_length=128),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> dict:
    """People with personal keys, with the budget of each that is fullest."""
    asked = {"state": state, "group": group, "search": search.strip(), "page": page, "page_size": page_size}
    return await list_people(tables.db, tables.litellm_db, **asked)


@router.get("/api/admin/limits/people/summary")
async def read_people_summary(tables: OfAdmin) -> dict:
    return await count_people(tables.db, tables.litellm_db)


PageSize = Annotated[int, Query(ge=1, le=100)]


@router.get("/api/admin/limits/personal-keys")
async def read_personal_keys(tables: OfAdmin, page: int = Query(1, ge=1), page_size: PageSize = 10) -> dict:
    """Whether LiteLLM counts TPM and RPM of personal keys too, and the keys it has other values for."""
    return await read_status(tables.db, tables.litellm_db, page, page_size)


@router.put("/api/admin/limits/personal-keys")
async def count_only_in_gateway(tables: OfAdmin) -> dict:
    await only_in_gateway(tables.db, tables.litellm_db, by=tables.user.user_id)
    return await read_status(tables.db, tables.litellm_db)


@router.delete("/api/admin/limits/personal-keys")
async def count_in_litellm_too(tables: OfAdmin) -> dict:
    await count_in_both(tables.db, tables.litellm_db, by=tables.user.user_id)
    return await read_status(tables.db, tables.litellm_db)


@router.get("/api/admin/limits/own")
async def read_own(
    tables: OfAdmin,
    scope: Scope | None = None,
    search: str = Query("", max_length=128),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> dict:
    """Everyone with values of their own, whom a change of the defaults does not reach."""
    return await list_own(tables.db, tables.litellm_db, scope, search.strip(), page, page_size)

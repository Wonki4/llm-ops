"""What the portal keeps about access groups: their names, and the one everybody gets.

Their values are among the budgets and limits. The members themselves are in LiteLLM (``LiteLLM_UserTable.models``).
"""

import json
from collections.abc import Iterable
from typing import NamedTuple

from sqlalchemy import delete, select, text, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_model_rate_limit import CustomModelRateLimit as RateLimit
from app.services.personal_access import grant_entries

GROUP = "group"  # the scope of a group's rules. Its name is in their team_id.

_NAMES, _DEFAULT = "access_group_order", "default_access_group"  # the groups had an order once


class KeptGroups(NamedTuple):
    names: tuple[str, ...]  # LiteLLM forgets a group with its last model, the people in it do not
    default: str | None  # the group everybody gets

    def in_order(self, names: Iterable[str]) -> list[str]:
        """As the groups counted when an admin gave them an order: first the kept ones, and last the default one.

        Only gateways from before the largest value counted go by it. With the last of them it can go.
        """
        place = {name: i for i, name in enumerate(self.names)}
        return sorted(set(names), key=lambda name: (name == self.default, place.get(name, len(place)), name))


def _names(value: str | None) -> tuple[str, ...]:
    try:
        found = json.loads(value or "[]")
    except ValueError:
        return ()
    return tuple(name for name in found if isinstance(name, str)) if isinstance(found, list) else ()


async def kept_groups(db: AsyncSession) -> KeptGroups:
    rows = await db.execute(
        text("SELECT key, value FROM custom_portal_settings WHERE key IN (:names, :default)"),
        {"names": _NAMES, "default": _DEFAULT},
    )
    found = {row.key: row.value for row in rows}
    return KeptGroups(_names(found.get(_NAMES)), found.get(_DEFAULT) or None)


async def _save(db: AsyncSession, key: str, value: str, by: str) -> None:
    await db.execute(
        text(
            "INSERT INTO custom_portal_settings (key, value, updated_by) VALUES (:key, :value, :by) "
            "ON CONFLICT (key) DO UPDATE SET value = :value, updated_by = :by, updated_at = now()"
        ),
        {"key": key, "value": value, "by": by},
    )


async def save_names(db: AsyncSession, names: Iterable[str], by: str) -> None:
    """The caller commits, as with everything here that writes."""
    await _save(db, _NAMES, json.dumps(list(dict.fromkeys(names))), by)


async def save_default(db: AsyncSession, group: str | None, by: str) -> None:
    await _save(db, _DEFAULT, group or "", by)


async def groups_with_values(db: AsyncSession) -> set[str]:
    """The groups with a budget or a limit, also those LiteLLM does not have any more."""
    return set(await db.scalars(union(*(select(t.team_id).where(t.scope == GROUP) for t in (Budget, RateLimit)))))


async def groups_kept_here(db: AsyncSession) -> set[str]:
    """The groups that stay until an admin deletes them, even when LiteLLM does not have them any more.

    A deletion that broke off leaves such a group: people may still have its name.
    """
    names, default = await kept_groups(db)
    return await groups_with_values(db) | {*names, *([default] if default else [])}


async def forget_group_for_later(db: AsyncSession, group: str, models: Iterable[str] | None = None) -> bool:
    """Deployments that are out of LiteLLM do not go back into ``group``: all of them, or those called ``models``.

    Answers whether there was one."""
    called = "" if models is None else " AND coalesce(litellm_model_name, model_name) = ANY(:models)"
    result = await db.execute(
        text(
            "UPDATE custom_model_deployment SET litellm_access_groups = litellm_access_groups - :group"
            f" WHERE litellm_access_groups ? :group{called}"
        ),
        {"group": group} | ({} if models is None else {"models": list(models)}),
    )
    return result.rowcount > 0


async def forget_group(db: AsyncSession, group: str) -> None:
    """Without its rules and its name a new group of that name starts with nothing, and a model that is out of
    LiteLLM for now does not bring the name back."""
    for table in (Budget, RateLimit):
        await db.execute(delete(table).where(table.scope == GROUP, table.team_id == group))
    await forget_group_for_later(db, group)
    names = (await kept_groups(db)).names
    if group in names:
        await db.execute(
            text("UPDATE custom_portal_settings SET value = :value WHERE key = :key"),
            {"key": _NAMES, "value": json.dumps([name for name in names if name != group])},
        )


async def granted_to(litellm_db: AsyncSession, user_ids: Iterable[str]) -> dict[str, list[str]]:
    """The groups and single models each person was given. A single model does no harm where groups are looked for."""
    rows = await litellm_db.execute(
        text('SELECT user_id, models FROM "LiteLLM_UserTable" WHERE user_id = ANY(:ids)'), {"ids": list(user_ids)}
    )
    return {row.user_id: grant_entries(row.models) for row in rows}

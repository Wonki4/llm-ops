"""The people of an access group: those whose access in LiteLLM (``LiteLLM_UserTable.models``) names it.

A group can have tens of thousands of people and LiteLLM's API changes one at a time, so this writes its table.
LiteLLM remembers the access of a person for a minute, whichever way it was changed.
"""

import json
from collections.abc import Iterable, Iterator
from typing import NamedTuple

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.personal_access import ALL_PROXY_MODELS, NO_DEFAULT_MODELS, PREGRANT_MARKER

CHUNK = 5000  # people in one transaction: LiteLLM writes what they spend into the same rows

_USERS = '"LiteLLM_UserTable"'
_HAS = "CAST(:group AS text) = ANY(COALESCE(models, '{}'))"
# What add_grant_entry and remove_grant_entry make of the list of one person.
_WITH = f"array_append(array_remove(models, '{NO_DEFAULT_MODELS}'), CAST(:group AS text))"
_REST, _NOTHING = "array_remove(models, CAST(:group AS text))", f"ARRAY['{NO_DEFAULT_MODELS}']"
_WITHOUT = f"CASE WHEN {_REST} <@ {_NOTHING} THEN {_NOTHING} ELSE {_REST} END"
# What the group for everybody means for a person: a field of Everyone, or None for LiteLLM's own user. LiteLLM
# reads an empty list as every model, so a group would take models away from who has a key made outside the portal.
_STANDING = f"""CASE
    WHEN user_id = 'default_user_id' THEN NULL
    WHEN {_HAS} THEN 'has_it'
    WHEN '{ALL_PROXY_MODELS}' = ANY(models) THEN 'has_all'
    WHEN cardinality(models) > 0 AND models <@ {_NOTHING} THEN 'has_none'
    WHEN COALESCE(cardinality(models), 0) = 0
         AND user_id IN (SELECT k.user_id FROM "LiteLLM_VerificationToken" k WHERE k.team_id IS NULL)
    THEN 'outside_keys'
    ELSE 'gives' END"""


class Everyone(NamedTuple):
    """How many people a group for everybody would be given to, and why the others are left as they are."""

    gives: int = 0
    has_it: int = 0
    has_all: int = 0  # every model already
    has_none: int = 0  # an admin set them to no access
    outside_keys: int = 0  # never given access, but with a key made outside the portal


def _chunks(user_ids: Iterable[str]) -> Iterator[list[str]]:
    ids = sorted(set(user_ids))
    return (ids[at : at + CHUNK] for at in range(0, len(ids), CHUNK))


async def _change(litellm_db: AsyncSession, models: str, who: str, **values) -> set[str]:
    """Set the access of the first people ``who`` is true for, and commit.

    The rows are locked in the order LiteLLM locks them in, or the two could wait for each other.
    """
    changed = await litellm_db.scalars(
        text(
            f"WITH chosen AS (SELECT user_id FROM {_USERS} WHERE {who} "
            f'ORDER BY user_id COLLATE "C" LIMIT {CHUNK} FOR UPDATE) '
            f"UPDATE {_USERS} AS person SET models = {models} FROM chosen "
            "WHERE person.user_id = chosen.user_id RETURNING person.user_id"
        ),
        values,
    )
    user_ids = set(changed)
    await litellm_db.commit()
    return user_ids


async def add(litellm_db: AsyncSession, group: str, user_ids: Iterable[str]) -> set[str]:
    """Put them in the group. Returns those who were not in it. Who LiteLLM does not know is left out."""
    added = set()
    for ids in _chunks(user_ids):
        added |= await _change(litellm_db, _WITH, f"user_id = ANY(:ids) AND NOT {_HAS}", group=group, ids=ids)
    return added


async def add_ahead(litellm_db: AsyncSession, group: str, emails: dict[str, str | None]) -> set[str]:
    """Put people in the group who LiteLLM does not know yet. The mark gives them the rest at their first login."""
    added = set()
    for ids in _chunks(emails):
        new = await litellm_db.scalars(
            text(
                f"INSERT INTO {_USERS} (user_id, user_email, spend, models, metadata) "
                "SELECT id, email, 0, ARRAY[CAST(:group AS text)], CAST(:mark AS jsonb) "
                "FROM unnest(CAST(:ids AS text[]), CAST(:emails AS text[])) AS person(id, email) "
                "ON CONFLICT (user_id) DO NOTHING RETURNING user_id"
            ),
            {
                "group": group,
                "mark": json.dumps({PREGRANT_MARKER: True}),
                "ids": ids,
                "emails": [emails[user_id] for user_id in ids],
            },
        )
        added |= set(new)
        await litellm_db.commit()
    return added | await add(litellm_db, group, emails.keys() - added)  # who signed in meanwhile


async def remove(litellm_db: AsyncSession, group: str, user_ids: Iterable[str] | None) -> int:
    """Take them out of the group, or everybody with None. Returns how many were in it.

    Nobody is left with an empty list: LiteLLM reads that as every model.
    """
    removed = 0
    if user_ids is None:
        while changed := await _change(litellm_db, _WITHOUT, _HAS, group=group):
            removed += len(changed)
    else:
        for ids in _chunks(user_ids):
            removed += len(await _change(litellm_db, _WITHOUT, f"user_id = ANY(:ids) AND {_HAS}", group=group, ids=ids))
    return removed


async def count_everyone(litellm_db: AsyncSession, group: str) -> Everyone:
    rows = await litellm_db.execute(
        text(f"SELECT {_STANDING} AS standing, count(*) AS people FROM {_USERS} GROUP BY 1"), {"group": group}
    )
    return Everyone(**{row.standing: row.people for row in rows if row.standing})


async def give_everyone(litellm_db: AsyncSession, group: str) -> int:
    """Put everybody in the group who gets it. Returns how many. When it breaks off, the next call goes on."""
    given = 0
    while changed := await _change(litellm_db, _WITH, f"{_STANDING} = 'gives'", group=group):
        given += len(changed)
    return given


async def give_newcomer(litellm_db: AsyncSession, group: str, user_id: str) -> None:
    await _change(litellm_db, _WITH, f"user_id = :user_id AND {_STANDING} = 'gives'", group=group, user_id=user_id)


async def people_called(db: AsyncSession, search: str) -> list[str]:
    """The ids in LiteLLM of those whose name or email address, as the portal knows it, has ``search`` in it."""
    found = await db.scalars(
        text(
            "SELECT coalesce(litellm_user_id, user_id) FROM custom_users "
            "WHERE strpos(lower(display_name), lower(:search)) > 0 OR strpos(lower(email), lower(:search)) > 0"
        ),
        {"search": search},
    )
    return list(found)


async def page_of(
    db: AsyncSession, litellm_db: AsyncSession, names: list[str], search: str, page: int, page_size: int
) -> tuple[int, list[dict]]:
    """How many people have one of ``names`` in their access, and one page of them.

    Looks for ``search`` in their id, and in the name and email address the portal knows.
    """
    who, values = f"FROM {_USERS} WHERE models && CAST(:names AS text[])", {"names": names}
    if search:
        who += " AND (strpos(lower(user_id), lower(:search)) > 0 OR user_id = ANY(:known))"
        values |= {"search": search, "known": await people_called(db, search)}
    total = await litellm_db.scalar(text(f"SELECT count(*) {who}"), values)
    rows = await litellm_db.execute(
        text(f"SELECT user_id, models {who} ORDER BY user_id LIMIT :size OFFSET :before"),
        values | {"size": page_size, "before": (page - 1) * page_size},
    )
    return total, [{"user_id": row.user_id, "models": list(row.models)} for row in rows]

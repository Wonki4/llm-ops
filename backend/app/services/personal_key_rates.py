"""TPM and RPM of personal keys, counted by LiteLLM too or by the gateway alone.

The portal puts TPM and RPM into LiteLLM with every key it makes. LiteLLM counts them over all models, so they hold a
model back that is outside the total of all models here. A super user can empty them once every request passes the
gateway, and fill them again. Only what the portal itself put there is emptied. Another value was set by somebody.
"""

from collections.abc import Sequence

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.custom_model_rate_limit import CustomModelRateLimit as RateLimit
from app.db.models.custom_personal_key_rate import CustomPersonalKeyRate as KeyRate
from app.services.model_budgets import ALL_MODELS
from app.services.own_limits import names_of
from app.services.portal_keys import (
    default_rate_limits,
    hold_only_gateway,
    is_only_gateway,
    set_only_gateway,
    write_down,
)

Rate = tuple[int | None, int | None]

_PART = 5000  # keys in one transaction

# A key without a person belongs to a system. Nothing in the gateway holds it, so it keeps what it has.
_PERSONAL = "team_id IS NULL AND user_id <> ''"
_NOT_OWN = "token NOT IN (SELECT unnest(CAST(:own AS text[])))"  # with a total in the gateway that is the key's own
_SAME = f"coalesce(tpm_limit = :tpm AND rpm_limit = :rpm, false) AND {_NOT_OWN}"
_SET = "coalesce(tpm_limit, rpm_limit) IS NOT NULL"


async def _own_totals(db: AsyncSession, scope: str) -> dict[str, Rate]:
    """TPM and RPM over all models that a person or a key has of its own. The empty name is the default."""
    rules = await db.scalars(select(RateLimit).filter_by(scope=scope, team_id="", model=ALL_MODELS))
    return {rule.key_hash if scope == "key" else rule.user_id: (rule.tpm, rule.rpm) for rule in rules}


async def _asked(db: AsyncSession) -> dict:
    """What tells the keys apart, for the queries."""
    tpm, rpm = await default_rate_limits(db, None)
    return {"tpm": tpm, "rpm": rpm, "own": sorted((await _own_totals(db, "key")).keys() - {""})}


# ─── Reading ──────────────────────────────────────────────────


async def read_status(db: AsyncSession, litellm_db: AsyncSession, page: int = 1, page_size: int = 10) -> dict:
    """How many keys the change is about, and those that keep their values.

    ``emptied`` without ``only_gateway`` are keys that are still to be filled again.
    """
    asked = await _asked(db)
    counted = (
        await litellm_db.execute(
            text(
                f'SELECT count(*) FILTER (WHERE {_SAME}) AS same, count(*) AS every FROM "LiteLLM_VerificationToken" '
                f"WHERE {_PERSONAL} AND {_SET}"
            ),
            asked,
        )
    ).one()
    others = await litellm_db.execute(
        text(
            'SELECT user_id, key_alias, tpm_limit AS tpm, rpm_limit AS rpm FROM "LiteLLM_VerificationToken" '
            f"WHERE {_PERSONAL} AND {_SET} AND NOT ({_SAME}) "
            "ORDER BY user_id, key_alias, token LIMIT :size OFFSET :skip"
        ),
        asked | {"size": page_size, "skip": (page - 1) * page_size},
    )
    items = [dict(row) for row in others.mappings()]
    names = await names_of(db, {item["user_id"] for item in items})
    tpm, rpm = (await _own_totals(db, "user")).get("", (None, None))
    return {
        "only_gateway": await is_only_gateway(db),
        "tpm": asked["tpm"],
        "rpm": asked["rpm"],
        "same": counted.same,
        "other": counted.every - counted.same,
        "emptied": await db.scalar(text("SELECT count(*) FROM custom_personal_key_rate")),
        "items": [item | {"name": names.get(item["user_id"])} for item in items],
        "default": {"tpm": tpm, "rpm": rpm},
    }


# ─── Changing ─────────────────────────────────────────────────


async def only_in_gateway(db: AsyncSession, litellm_db: AsyncSession, by: str) -> None:
    """Empty what the portal put into LiteLLM. It can be called again for what is left, and when it was stopped."""
    await hold_only_gateway(db)
    people = await _own_totals(db, "user")
    if None in people.pop("", (None, None)):
        detail = "Set TPM and RPM for all models in the default of people first. They hold everybody after this"
        raise HTTPException(status_code=409, detail=detail)
    await set_only_gateway(db, True, by)
    await _of_people(litellm_db, people, empty=True)
    await litellm_db.commit()
    await db.commit()

    asked, last = await _asked(db), ""
    while keys := await _next_keys(litellm_db, asked, last):
        # They are written down before they are emptied, or nobody would know them after a stop in between.
        # Somebody may undo it meanwhile, which is looked at with every part.
        if not await hold_only_gateway(db):
            break
        await write_down(db, keys, (asked["tpm"], asked["rpm"]))
        await db.commit()
        if not await hold_only_gateway(db):
            break
        await _empty(litellm_db, keys, asked)
        await litellm_db.commit()
        await db.commit()
        last = keys[-1]
    await db.commit()


async def count_in_both(db: AsyncSession, litellm_db: AsyncSession, by: str) -> None:
    """Fill again what was emptied, where it is still empty. People's own totals go to LiteLLM too, as before."""
    await hold_only_gateway(db)
    people = await _own_totals(db, "user")
    people.pop("", None)
    await set_only_gateway(db, False, by)
    await _of_people(litellm_db, people, empty=False)
    await litellm_db.commit()
    await db.commit()

    while not await hold_only_gateway(db):
        kept = (await db.scalars(select(KeyRate).order_by(KeyRate.key_hash).limit(_PART))).all()
        if not kept:
            break
        own = await _own_totals(db, "key")
        await _fill(litellm_db, [key for key in kept if key.key_hash not in own])
        await litellm_db.commit()
        done = {"keys": [key.key_hash for key in kept]}
        await db.execute(text("DELETE FROM custom_personal_key_rate WHERE key_hash = ANY(:keys)"), done)
        await db.commit()
    await db.commit()


async def _next_keys(litellm_db: AsyncSession, asked: dict, last: str) -> list[str]:
    keys = await litellm_db.scalars(
        text(
            f'SELECT token FROM "LiteLLM_VerificationToken" WHERE {_PERSONAL} AND {_SAME} AND token > :last '
            "ORDER BY token LIMIT :part"
        ),
        asked | {"last": last, "part": _PART},
    )
    return list(keys)


async def _empty(litellm_db: AsyncSession, keys: Sequence[str], asked: dict) -> None:
    await litellm_db.execute(
        text(
            'UPDATE "LiteLLM_VerificationToken" SET tpm_limit = NULL, rpm_limit = NULL '
            f"WHERE token = ANY(:keys) AND {_PERSONAL} AND {_SAME}"
        ),
        asked | {"keys": list(keys)},
    )


async def _fill(litellm_db: AsyncSession, keys: Sequence[KeyRate]) -> None:
    # Nearly all have the same. Joined with their values, the keys would be compared one by one right after emptying:
    # PostgreSQL does not know by then that so many are empty.
    for tpm, rpm in {(key.tpm, key.rpm) for key in keys}:
        await litellm_db.execute(
            text(
                'UPDATE "LiteLLM_VerificationToken" SET tpm_limit = :tpm, rpm_limit = :rpm '
                f"WHERE token = ANY(:keys) AND {_PERSONAL} AND tpm_limit IS NULL AND rpm_limit IS NULL"
            ),
            {"tpm": tpm, "rpm": rpm, "keys": [key.key_hash for key in keys if (key.tpm, key.rpm) == (tpm, rpm)]},
        )


async def _of_people(litellm_db: AsyncSession, own: dict[str, Rate], *, empty: bool) -> None:
    """Own totals of people. One that LiteLLM has with another value was set there, and stays."""
    changes = []
    for user_id, rate in own.items():
        (tpm, rpm), now = ((None, None), rate) if empty else (rate, (None, None))
        changes.append({"person": user_id, "tpm": tpm, "rpm": rpm, "tpm_now": now[0], "rpm_now": now[1]})
    if changes:
        await litellm_db.execute(
            text(
                'UPDATE "LiteLLM_UserTable" SET tpm_limit = :tpm, rpm_limit = :rpm WHERE user_id = :person '
                "AND tpm_limit IS NOT DISTINCT FROM :tpm_now AND rpm_limit IS NOT DISTINCT FROM :rpm_now"
            ),
            changes,
        )

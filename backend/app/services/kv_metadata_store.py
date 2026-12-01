"""Keep model metadata results in the portal database.

A result then survives a restart and is shared by the API and the worker,
which each kept their own copy in memory for ten minutes before.
"""

import asyncio
from datetime import timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.db.models.custom_model_metadata import CustomModelMetadata

# No usable table: not the portal database, not migrated yet, or not answering.
UNAVAILABLE = object()
_DB_TIMEOUT = 1.5
_ERRORS = (SQLAlchemyError, OSError, TimeoutError)
# Recipes change their image and storage over time; results nobody has renewed for this long go.
_KEEP = timedelta(days=180)


def _sessions(db):
    # Its own short transaction: the result is visible to the other process at once
    # and a failure here cannot break the caller's transaction.
    bind = getattr(db, "bind", None)
    if isinstance(bind, AsyncEngine) and bind.dialect.name == "postgresql":
        return async_sessionmaker(bind)
    return None


async def load(db, key):
    """(payload, age in seconds), None when nothing is stored, or UNAVAILABLE."""
    sessions = _sessions(db)
    if sessions is None:
        return UNAVAILABLE
    table = CustomModelMetadata
    age = func.extract("epoch", func.now() - table.fetched_at)
    try:
        async with asyncio.timeout(_DB_TIMEOUT), sessions.begin() as session:
            row = (await session.execute(select(table.payload, age).where(table.key == key))).first()
    except _ERRORS:
        return UNAVAILABLE
    return None if row is None else (row[0], float(row[1]))


async def save(db, key, model, payload):
    """Store the result, replacing an earlier one. False when it could not be stored."""
    sessions = _sessions(db)
    if sessions is None:
        return False
    table = CustomModelMetadata
    row = insert(table).values(key=key, model=model, payload=payload, fetched_at=func.now())
    row = row.on_conflict_do_update(
        index_elements=[table.key], set_={"model": model, "payload": payload, "fetched_at": func.now()},
    )
    try:
        async with asyncio.timeout(_DB_TIMEOUT), sessions.begin() as session:
            await session.execute(row)
            await session.execute(delete(table).where(table.fetched_at < func.now() - _KEEP))
    except _ERRORS:
        return False
    return True


async def forget(db, key):
    sessions = _sessions(db)
    if sessions is None:
        return
    try:
        async with asyncio.timeout(_DB_TIMEOUT), sessions.begin() as session:
            await session.execute(delete(CustomModelMetadata).where(CustomModelMetadata.key == key))
    except _ERRORS:
        pass

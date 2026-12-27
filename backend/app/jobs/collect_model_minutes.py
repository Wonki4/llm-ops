"""Add up LiteLLM's request log per model and minute, so that a screen never has to read the log.

A few minutes at a time, once, and at least an hour after they ended: a call gets into the log when it ends, so
long ones come late. The counts of a piece are saved together with the mark that it is in.

LiteLLM needs its database for every call, so this reads it on one core, rests as long as it read, and takes
less at once when a piece took long. What costs the most is to open the metadata of a row. It is opened once,
and of a busy model only for some of the calls.
"""

import asyncio
import json
import logging
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.custom_model_capacity import CustomModelMinute as Row
from app.db.session import async_session_factory, litellm_session_factory
from app.services.model_load import TARGETS
from app.services.model_minutes import read_mark, save_collected_until

logger = logging.getLogger(__name__)

HOUR = timedelta(hours=1)
SIZES = (10, 5, 2, 1)  # minutes that are read at once
AT_FIRST = timedelta(days=1)
KEPT = timedelta(days=30)
TOO_LONG = 600  # seconds for one turn, and until a worker that went silent loses the lock
SLOW, FAST = 20, 5  # seconds: read less at once from here on, and more again below
OPENED = 200  # calls of a model per minute that are enough to tell how much came from the cache
CYCLE = 37_000  # milliseconds, of which the calls that end in the first part are chosen
_REST, _NOTHING = 1, 300  # seconds until the next turn: at least, and when nothing is due
_CANCELLED = "57014"  # what PostgreSQL calls a query that took too long

# A call that failed counts when the server got it: it did not answer in time (408), it broke (5xx), or LiteLLM
# let all servers rest, which has no code. Other failures are about the caller. A break that is not about being
# reached (500) can come from what was asked, so it does not say that the server was slow.
# How much of the input the server read from its cache is not known of a call that failed.
# The log lies on the disk in the order in which the calls ended. So the calls to look into are taken in runs that
# ended together: picked one by one, they cost as much as all of them. A cycle that is not a minute moves the runs
# through the minute, else what starts with every minute would be looked into always or never.
# OFFSET 0 keeps PostgreSQL from putting the metadata wherever ``detail`` is used, and opening it each time.
_COUNT = text(f"""
WITH calls AS (
  SELECT minute, model, prompt_tokens, completion_tokens, failed, waited,
         NOT failed AND chosen AS looked_into,
         CASE WHEN failed THEN coalesce(detail->>'error_code', '') ELSE '' END AS code,
         CASE WHEN failed THEN coalesce(detail->>'error_class', '') ELSE '' END AS error,
         CASE WHEN NOT failed AND jsonb_typeof(detail) = 'number'
              THEN least(greatest(cast(detail AS numeric), 0), prompt_tokens) END AS cached
  FROM (
    SELECT minute, model, prompt_tokens, completion_tokens, failed, chosen,
           CASE WHEN NOT failed AND "completionStartTime" < "endTime"
                THEN extract(epoch FROM "completionStartTime" - "startTime") END AS waited,
           CASE WHEN failed THEN metadata->'error_information'
                WHEN chosen THEN metadata #> '{{usage_object,prompt_tokens_details,cached_tokens}}' END AS detail
    FROM (
      SELECT date_trunc('minute', "startTime") AT TIME ZONE 'UTC' AS minute, model_group AS model,
             prompt_tokens, completion_tokens, "startTime", "endTime", "completionStartTime", metadata,
             coalesce(status, '') = 'failure' AS failed,
             coalesce(cast(date_part('epoch', "endTime") * 1000 AS bigint) % {CYCLE}
                      * cast(cast(:every AS jsonb)->>model_group AS integer) < {CYCLE}, true) AS chosen
      FROM "LiteLLM_SpendLogs"
      WHERE "startTime" >= :start AND "startTime" < :end
        AND model_group <> '' AND length(model_group) <= 256 AND coalesce(cache_hit, '') <> 'True'
    ) log
    OFFSET 0
  ) opened
), judged AS (
  SELECT *, failed AND (code IN ('408', '502', '503', '504')
                        OR error IN ('APIConnectionError', 'RouterRateLimitError')) AS unanswered
  FROM calls
)
SELECT model, minute, count(*) AS requests,
       coalesce(sum(prompt_tokens), 0) AS input_tokens, coalesce(sum(completion_tokens), 0) AS output_tokens,
       cast(coalesce(sum(floor(cached)), 0) AS bigint) AS cached_tokens,
       coalesce(sum(prompt_tokens) FILTER (WHERE looked_into), 0) AS looked_into,
       count(*) FILTER (WHERE failed) AS failed,
       coalesce(sum(prompt_tokens) FILTER (WHERE failed), 0) AS failed_input_tokens,
       count(waited) AS known, count(*) FILTER (WHERE unanswered) AS unanswered,
       ARRAY[{", ".join(f"count(*) FILTER (WHERE waited > {target})" for target in TARGETS)}] AS late
FROM judged WHERE NOT failed OR unanswered OR code LIKE '5__'
GROUP BY 1, 2
""")


def _now() -> datetime:
    return datetime.now(UTC)


def _clock() -> float:
    return time.monotonic()


async def _one_in(db: AsyncSession, start: datetime) -> dict[str, int]:
    """Of each busy model one call in so many is looked into. How busy it is, the hour before tells."""
    most = func.max(Row.requests)
    rows = await db.execute(
        select(Row.model, most)
        .where(Row.minute >= start - HOUR, Row.minute < start)
        .group_by(Row.model)
        .having(most > OPENED)
    )
    return {model: -(-requests // OPENED) for model, requests in rows}


def _estimate_cached(found: list[dict], every: dict[str, int]) -> None:
    """What came from the cache, from the calls that were looked into to all that were answered.

    All minutes of a piece share one rate. A rate per minute would move so much with the few calls behind it that
    the busiest minutes would look busier than they were.
    """
    opened, cached = dict.fromkeys(every, 0), dict.fromkeys(every, 0)
    for row in found:
        if row["model"] in every:
            opened[row["model"]] += row["looked_into"]
            cached[row["model"]] += row["cached_tokens"]
    for row in found:
        del row["looked_into"]
        if model_opened := opened.get(row["model"]):
            answered = row["input_tokens"] - row["failed_input_tokens"]
            row["cached_tokens"] = answered * cached[row["model"]] // model_opened


async def _count(litellm_db: AsyncSession, start: datetime, end: datetime, every: dict[str, int]) -> list[dict]:
    await litellm_db.execute(text("SET LOCAL statement_timeout = '60s'"))
    await litellm_db.execute(text("SET LOCAL max_parallel_workers_per_gather = 0"))
    # LiteLLM keeps UTC without a time zone.
    between = {"start": start.replace(tzinfo=None), "end": end.replace(tzinfo=None)}
    rows = await litellm_db.execute(_COUNT, {**between, "every": json.dumps(every)})
    found = [dict(row) for row in rows.mappings()]
    await litellm_db.commit()  # Nothing was written. LiteLLM's database need not keep a transaction open for us.
    _estimate_cached(found, every)
    return found


async def collect_next(db: AsyncSession, litellm_db: AsyncSession, now: datetime, minutes: int) -> bool:
    """Whether there was a piece of so many minutes to add up."""
    if not await db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended('portal.model_minutes', 0))")):
        return False
    await db.execute(text(f"SET LOCAL idle_in_transaction_session_timeout = '{TOO_LONG}s'"))
    this_hour = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    start = max(await read_mark(db) or this_hour - AT_FIRST, this_hour - KEPT)
    end = start + timedelta(minutes=minutes)
    if now < end + HOUR:
        return False
    counted = await _count(litellm_db, start, end, await _one_in(db, start))
    await db.execute(delete(Row).where(Row.minute >= start, Row.minute < end))
    if counted:
        # The minutes of a model lie together, as a screen reads weeks of one model.
        await db.execute(insert(Row), sorted(counted, key=lambda row: (row["model"], row["minute"])))
    await db.execute(delete(Row).where(Row.minute < now - KEPT))
    await save_collected_until(db, end)
    await db.commit()
    return True


async def _next(minutes: int) -> bool:
    async with async_session_factory() as db, litellm_session_factory() as litellm_db:
        return await collect_next(db, litellm_db, _now(), minutes)


async def turn(size: int) -> tuple[int, float]:
    """One piece, if one is due. Which of SIZES to take next, and the seconds until then."""
    began = _clock()
    work = asyncio.create_task(_next(SIZES[size]))
    try:
        done, _ = await asyncio.wait({work}, timeout=TOO_LONG)
        if not done:
            raise TimeoutError(f"a database did not answer within {TOO_LONG} seconds")
        if not work.result():
            return size, _NOTHING
        took = _clock() - began
        if took > SLOW:
            size = min(size + 1, len(SIZES) - 1)
        elif took < FAST:
            size = max(size - 1, 0)
        return size, max(took, _REST)
    except Exception as exc:
        if getattr(getattr(exc, "orig", None), "sqlstate", None) == _CANCELLED and size + 1 < len(SIZES):
            return size + 1, max(_clock() - began, _REST)
        logger.warning("The minutes of the models wait: %s: %s", type(exc).__name__, str(exc).partition("\n")[0])
        return size, _NOTHING
    finally:
        # Told to stop, but not waited for: the driver waits for a connection that went dead even to close it.
        work.cancel()


async def collect_minutes_loop() -> None:
    size = 0
    while True:
        size, rest = await turn(size)
        await asyncio.sleep(rest)

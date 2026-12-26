"""Add up LiteLLM's request log per model and minute, so that a screen never has to read the log.

One hour at a time, once, and at least an hour after it ended: a call gets into the log when it ends, so
long ones come late. The counts of an hour are saved together with the mark that it is in.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, insert, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.custom_model_capacity import CustomModelMinute as Row
from app.db.session import async_session_factory, litellm_session_factory
from app.services.model_load import TARGETS
from app.services.model_minutes import collected_until, save_collected_until

logger = logging.getLogger(__name__)

HOUR = timedelta(hours=1)
SLICE = timedelta(minutes=10)
AT_FIRST = timedelta(days=14)
KEPT = timedelta(days=30)
TOO_LONG = 600  # seconds for one turn, and until a worker that went silent loses the lock
PAUSE = 1  # seconds between two reads, so that LiteLLM's database gets a rest
_MORE, _NOTHING = 20, 300  # seconds until the next turn

# A call that failed counts when the server got it: it did not answer in time (408), it broke (5xx), or LiteLLM
# let all servers rest, which has no code. Other failures are about the caller. A break that is not about being
# reached (500) can come from what was asked, so it does not say that the server was slow.
# How much of the input the server read from its cache is not known of a call that failed.
_CACHED = "metadata #> '{usage_object,prompt_tokens_details,cached_tokens}'"
_COUNT = text(f"""
WITH calls AS (
  SELECT date_trunc('minute', "startTime") AT TIME ZONE 'UTC' AS minute, model_group AS model,
         prompt_tokens, completion_tokens, coalesce(status, '') = 'failure' AS failed,
         coalesce(metadata->'error_information'->>'error_code', '') AS code,
         coalesce(metadata->'error_information'->>'error_class', '') AS error,
         CASE WHEN coalesce(status, '') <> 'failure' AND "completionStartTime" < "endTime"
              THEN extract(epoch FROM "completionStartTime" - "startTime") END AS waited,
         CASE WHEN coalesce(status, '') <> 'failure' AND jsonb_typeof({_CACHED}) = 'number'
              THEN least(greatest(cast({_CACHED} AS numeric), 0), prompt_tokens) END AS cached
  FROM "LiteLLM_SpendLogs"
  WHERE "startTime" >= :start AND "startTime" < :end
    AND model_group <> '' AND length(model_group) <= 256 AND coalesce(cache_hit, '') <> 'True'
), judged AS (
  SELECT *, failed AND (code IN ('408', '502', '503', '504')
                        OR error IN ('APIConnectionError', 'RouterRateLimitError')) AS unanswered
  FROM calls
)
SELECT model, minute, count(*) AS requests,
       coalesce(sum(prompt_tokens), 0) AS input_tokens, coalesce(sum(completion_tokens), 0) AS output_tokens,
       cast(coalesce(sum(floor(cached)), 0) AS bigint) AS cached_tokens,
       count(*) FILTER (WHERE failed) AS failed,
       coalesce(sum(prompt_tokens) FILTER (WHERE failed), 0) AS failed_input_tokens,
       count(waited) AS known, count(*) FILTER (WHERE unanswered) AS unanswered,
       ARRAY[{", ".join(f"count(*) FILTER (WHERE waited > {target})" for target in TARGETS)}] AS late
FROM judged WHERE NOT failed OR unanswered OR code LIKE '5__'
GROUP BY 1, 2
""")


def _now() -> datetime:
    return datetime.now(UTC)


async def _count(litellm_db: AsyncSession, start: datetime, end: datetime) -> list[dict]:
    await litellm_db.execute(text("SET LOCAL statement_timeout = '60s'"))
    # LiteLLM keeps UTC without a time zone.
    rows = await litellm_db.execute(_COUNT, {"start": start.replace(tzinfo=None), "end": end.replace(tzinfo=None)})
    found = [dict(row) for row in rows.mappings()]
    await litellm_db.commit()  # Nothing was written. LiteLLM's database need not keep a transaction open for us.
    return found


async def collect_next_hour(db: AsyncSession, litellm_db: AsyncSession, now: datetime, pause: float = PAUSE) -> bool:
    """Whether there was an hour to add up."""
    if not await db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended('portal.model_minutes', 0))")):
        return False
    await db.execute(text(f"SET LOCAL idle_in_transaction_session_timeout = '{TOO_LONG}s'"))
    this_hour = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    start = max(await collected_until(db) or this_hour - AT_FIRST, this_hour - KEPT)
    end = start + HOUR
    if now < end + HOUR:
        return False
    counted, at = [], start
    while at < end:
        counted += await _count(litellm_db, at, at + SLICE)
        at += SLICE
        await asyncio.sleep(pause)
    await db.execute(delete(Row).where(Row.minute >= start, Row.minute < end))
    if counted:
        # The minutes of a model lie together, as a screen reads weeks of one model.
        await db.execute(insert(Row), sorted(counted, key=lambda row: (row["model"], row["minute"])))
    await db.execute(delete(Row).where(Row.minute < now - KEPT))
    await save_collected_until(db, end)
    await db.commit()
    return True


async def _next_hour() -> bool:
    async with async_session_factory() as db, litellm_session_factory() as litellm_db:
        return await collect_next_hour(db, litellm_db, _now(), PAUSE)


async def turn() -> int:
    """One hour, if one is due. The seconds until the next turn."""
    work = asyncio.create_task(_next_hour())
    try:
        done, _ = await asyncio.wait({work}, timeout=TOO_LONG)
        if not done:
            raise TimeoutError(f"a database did not answer within {TOO_LONG} seconds")
        return _MORE if work.result() else _NOTHING
    except Exception as exc:
        logger.warning("The minutes of the models wait: %s: %s", type(exc).__name__, str(exc).partition("\n")[0])
        return _NOTHING
    finally:
        # Told to stop, but not waited for: the driver waits for a connection that went dead even to close it.
        work.cancel()


async def collect_minutes_loop() -> None:
    while True:
        await asyncio.sleep(await turn())

"""LiteLLM's request log, added up per model and minute."""

import asyncio
import json
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.db.models.custom_model_capacity import CustomModelMinute as Row
from app.jobs import collect_model_minutes as job
from app.services.model_load import Counted
from app.services.model_minutes import collected_until, read_minutes, save_collected_until

NOW = datetime(2026, 12, 22, 15, 30, tzinfo=UTC)
HOUR = datetime(2026, 12, 22, 13, tzinfo=UTC)  # the last one that is over for an hour
AT = HOUR + timedelta(minutes=10, seconds=20)
NONE_LATE = [0] * 8


def call(first=None, took=30, **more):
    """A call that got its first token after ``first`` seconds, or no such time."""
    return dict(model="glm-5", status="success", cache="False", took=took, first=first, code=None, error=None) | more


def failed(code, error):
    return call(status="failure", code=code, error=error)


@pytest.fixture
async def logs(db):
    await db.execute(
        text(
            'CREATE TEMP TABLE "LiteLLM_SpendLogs"("startTime" timestamp(3), "endTime" timestamp(3), '
            '"completionStartTime" timestamp(3), model_group text, status text, cache_hit text, '
            "prompt_tokens integer, completion_tokens integer, metadata jsonb)"
        )
    )

    async def add(call, at=AT, tokens=(100, 40), cached=...):
        start = at.astimezone(UTC).replace(tzinfo=None)
        first = None if call["first"] is None else start + timedelta(seconds=call["first"])
        information = {"error_code": call["code"], "error_class": call["error"]}
        metadata = {"error_information": information} if call["status"] == "failure" else {}
        if cached is not ...:
            metadata["usage_object"] = {"prompt_tokens_details": {"cached_tokens": cached}}
        await db.execute(
            text(
                'INSERT INTO "LiteLLM_SpendLogs" VALUES '
                "(:start, :end, :first, :model, :status, :cache, :input, :output, cast(:metadata AS jsonb))"
            ),
            dict(
                start=start, end=start + timedelta(seconds=call["took"]), first=first, model=call["model"],
                status=call["status"], cache=call["cache"], input=tokens[0], output=tokens[1],
                metadata=json.dumps(metadata),
            ),
        )

    await save_collected_until(db, HOUR)
    await db.commit()
    return add


async def rows(db):
    counts = (Row.requests, Row.input_tokens, Row.output_tokens, Row.known, Row.unanswered, Row.late)
    found = await db.execute(select(Row.model, Row.minute, *counts).order_by(Row.minute, Row.model))
    return [tuple(row) for row in found]


async def inputs(db):
    return (await db.execute(select(Row.input_tokens, Row.cached_tokens, Row.failed, Row.failed_input_tokens))).one()


async def collect(db, now=NOW):
    return await job.collect_next_hour(db, db, now, pause=0)


# ─── What counts ──────────────────────────────────────────────


@pytest.mark.parametrize(
    ("one", "counted"),
    [
        (call(first=4), (1, 0, [1, 1, 1, 0, 0, 0, 0, 0])),
        (call(first=5), (1, 0, [1, 1, 1, 0, 0, 0, 0, 0])),  # five seconds are not later than five
        (call(first=0.4), (1, 0, NONE_LATE)),
        (call(first=100, took=200), (1, 0, [1] * 8)),
        (call(first=30), (0, 0, NONE_LATE)),  # the whole answer at once
        (call(first=None), (0, 0, NONE_LATE)),
        (call(first=4, status=None), (1, 0, [1, 1, 1, 0, 0, 0, 0, 0])),
        (failed("408", "Timeout"), (0, 1, NONE_LATE)),
        (failed("502", "BadGatewayError"), (0, 1, NONE_LATE)),
        (failed("503", "ServiceUnavailableError"), (0, 1, NONE_LATE)),
        (failed("504", "Timeout"), (0, 1, NONE_LATE)),
        (failed("500", "APIConnectionError"), (0, 1, NONE_LATE)),
        (failed("", "RouterRateLimitError"), (0, 1, NONE_LATE)),  # every server rests
        (failed("500", "InternalServerError"), (0, 0, NONE_LATE)),
    ],
)
async def test_a_call_that_reached_the_server(db, logs, one, counted):
    await logs(one)
    assert await collect(db)
    known, unanswered, late = counted
    assert await rows(db) == [("glm-5", AT.replace(second=0), 1, 100, 40, known, unanswered, late)]


@pytest.mark.parametrize(
    "one",
    [
        failed("400", "BadRequestError"), failed("401", "AuthenticationError"), failed("404", "NotFoundError"),
        failed("429", "RateLimitError"), failed("", "BudgetExceededError"), failed(None, None),
        call(first=1, cache="True"), call(first=1, model=""), call(first=1, model=None),
        call(first=1, model="x" * 257), failed("503", "ServiceUnavailableError") | {"model": "x" * 9000},
    ],
)  # fmt: skip
async def test_a_call_that_does_not_tell_of_the_server(db, logs, one):
    await logs(one)
    await logs(call(first=1, model="other"))
    assert await collect(db)
    assert [row[0] for row in await rows(db)] == ["other"]


async def test_calls_are_added_up_by_the_minute_they_started(db, logs):
    second = AT + timedelta(minutes=1)
    await logs(call(first=2, took=7000), tokens=(10, 1))
    await logs(call(first=8), tokens=(20, 2))
    await logs(failed("503", "ServiceUnavailableError"), tokens=(30, 0))
    await logs(call(first=1), at=second)
    await logs(call(first=1, model="org/b"), at=second)
    await logs(call(first=1), at=HOUR - timedelta(milliseconds=1))
    await logs(call(first=1), at=HOUR + timedelta(hours=1))
    assert await collect(db)
    assert await rows(db) == [
        ("glm-5", AT.replace(second=0), 3, 60, 3, 2, 1, [2, 1, 1, 1, 0, 0, 0, 0]),
        ("glm-5", second.replace(second=0), 1, 100, 40, 1, 0, NONE_LATE),
        ("org/b", second.replace(second=0), 1, 100, 40, 1, 0, NONE_LATE),
    ]


async def test_tokens_read_from_the_cache(db, logs):
    await logs(call(first=1), cached=90)
    await logs(call(first=1))
    await logs(call(first=1), cached=250)  # more than there was: all of it
    await logs(failed("503", "ServiceUnavailableError"), tokens=(30, 0))
    assert await collect(db)
    assert await inputs(db) == (330, 190, 1, 30)


@pytest.mark.parametrize("told", [None, "90", "x", -5, True, {}, []])
async def test_a_cached_count_that_is_no_count(db, logs, told):
    await logs(call(first=1), cached=told)
    assert await collect(db)
    assert await inputs(db) == (100, 0, 0, 0)


async def test_a_cached_count_of_parts_and_of_too_much(db, logs):
    await logs(call(first=1), cached=12.7)
    await logs(call(first=1), cached=10**30)
    assert await collect(db)
    assert await inputs(db) == (200, 112, 0, 0)


async def test_a_session_in_another_time_zone(db, logs):
    await db.execute(text("SET TIME ZONE 'Asia/Kolkata'"))
    await logs(call(first=1), at=HOUR)
    await logs(call(first=1), at=HOUR + timedelta(minutes=59, seconds=59))
    assert await collect(db)
    assert [row[1] for row in await rows(db)] == [HOUR, HOUR + timedelta(minutes=59)]
    assert await collected_until(db) == HOUR + timedelta(hours=1)


# ─── Which hour is next ───────────────────────────────────────


async def test_the_first_time_it_goes_back_fourteen_days(db, logs):
    await db.execute(text("DELETE FROM custom_portal_settings"))
    begin = NOW.replace(minute=0) - timedelta(days=14)
    await logs(call(first=1), at=begin)
    await logs(call(first=1), at=begin - timedelta(seconds=1))
    assert await collected_until(db) is None
    assert await collect(db)
    assert [row[1] for row in await rows(db)] == [begin]
    assert await collected_until(db) == begin + timedelta(hours=1)


async def test_an_hour_is_read_once_it_is_over_for_an_hour(db, logs):
    assert not await collect(db, HOUR + timedelta(hours=2, seconds=-1))
    assert await collected_until(db) == HOUR
    assert await collect(db, HOUR + timedelta(hours=2))
    assert await collected_until(db) == HOUR + timedelta(hours=1)
    assert not await collect(db, HOUR + timedelta(hours=2))


async def test_the_same_hour_twice_gives_the_same(db, logs):
    await logs(call(first=4))
    assert await collect(db)
    once = await rows(db)
    await save_collected_until(db, HOUR)
    assert await collect(db)
    assert await rows(db) == once and len(once) == 1


async def test_after_a_long_break_it_goes_on_with_what_is_still_kept(db, logs):
    await save_collected_until(db, NOW - timedelta(days=50))
    begin = NOW.replace(minute=0) - timedelta(days=30)
    await logs(call(first=1), at=begin + timedelta(minutes=45))
    assert await collect(db)
    assert len(await rows(db)) == 1
    assert await collected_until(db) == begin + timedelta(hours=1)


async def test_what_is_older_than_thirty_days_goes_away(db, logs):
    kept = NOW - timedelta(days=30) + timedelta(minutes=1)
    for minute in (kept, kept - timedelta(minutes=2)):
        counts = dict.fromkeys(("requests", "input_tokens", "output_tokens", "known"), 1)
        nothing = dict.fromkeys(("cached_tokens", "failed", "failed_input_tokens", "unanswered"), 0)
        db.add(Row(model="glm-5", minute=minute, **counts, **nothing, late=NONE_LATE))
    await db.commit()
    assert await collect(db)
    assert [row[1] for row in await rows(db)] == [kept]


# ─── Several workers, and none of the table ───────────────────


async def test_only_one_works_at_a_time(db, logs):
    await logs(call(first=1))
    engine = create_async_engine(os.environ["RATE_LIMIT_TEST_DATABASE_URL"])
    async with engine.begin() as other:
        await other.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('portal.model_minutes', 0))"))
        assert not await collect(db)
    await engine.dispose()
    assert await rows(db) == [] and await collected_until(db) == HOUR
    assert await collect(db)


async def test_a_missing_log_table_is_told_and_tried_again(db, monkeypatch, caplog):
    @asynccontextmanager
    async def session():
        yield db

    monkeypatch.setattr(job, "async_session_factory", session)
    monkeypatch.setattr(job, "litellm_session_factory", session)
    assert await job.turn() == 300
    assert "LiteLLM_SpendLogs" in caplog.text and "Traceback" not in caplog.text


async def test_it_hurries_while_there_is_more(db, logs, monkeypatch):
    @asynccontextmanager
    async def session():
        yield db

    monkeypatch.setattr(job, "async_session_factory", session)
    monkeypatch.setattr(job, "litellm_session_factory", session)
    monkeypatch.setattr(job, "PAUSE", 0)
    monkeypatch.setattr(job, "_now", lambda: NOW)
    assert [await job.turn(), await job.turn()] == [20, 300]


async def test_a_connection_that_went_dead_does_not_hold_the_turn(db, monkeypatch, caplog):
    """The driver waits for an answer even when it is told to stop, and once more to close."""
    answered = asyncio.Event()

    @asynccontextmanager
    async def session():
        yield db

    async def dead(*_):
        try:
            await answered.wait()
        except asyncio.CancelledError:
            await answered.wait()

    monkeypatch.setattr(job, "async_session_factory", session)
    monkeypatch.setattr(job, "litellm_session_factory", session)
    monkeypatch.setattr(job, "collect_next_hour", dead)
    monkeypatch.setattr(job, "TOO_LONG", 0.05)
    turn = asyncio.create_task(job.turn())
    done, _ = await asyncio.wait({turn}, timeout=2)
    answered.set()
    assert done and turn.result() == 300
    assert "TimeoutError" in caplog.text


async def test_a_worker_that_is_told_to_stop_stops_the_hour_too(db, monkeypatch):
    started, stopped = asyncio.Event(), asyncio.Event()

    @asynccontextmanager
    async def session():
        yield db

    async def long(*_):
        started.set()
        try:
            await asyncio.sleep(3600)
        finally:
            stopped.set()

    monkeypatch.setattr(job, "async_session_factory", session)
    monkeypatch.setattr(job, "litellm_session_factory", session)
    monkeypatch.setattr(job, "collect_next_hour", long)
    turn = asyncio.create_task(job.turn())
    await started.wait()
    turn.cancel()
    await asyncio.wait({turn})
    await asyncio.wait_for(stopped.wait(), 1)


async def test_the_portal_takes_the_lock_from_a_worker_that_went_silent(db, logs, monkeypatch):
    await logs(call(first=1))
    allowed = set()

    async def count(session, *_):
        allowed.add(await session.scalar(text("SHOW idle_in_transaction_session_timeout")))
        return []

    monkeypatch.setattr(job, "_count", count)
    assert await collect(db)
    assert allowed == {"10min"}


# ─── Reading them again ───────────────────────────────────────


async def test_names_are_added_up_when_read(db, logs):
    later = AT + timedelta(minutes=5)
    for name, at in (("a", AT), ("b", AT), ("c", AT), ("b", later)):
        await logs(call(first=4, model=name), at=at, cached=30)
    await logs(failed("503", "ServiceUnavailableError") | {"model": "a"})
    assert await collect(db)
    first, second = AT.replace(second=0), later.replace(second=0)
    until = HOUR + timedelta(hours=1)
    assert await read_minutes(db, ["a", "b"], HOUR, until, target=3) == [
        Counted(first, 3, 300, 120, 2, 2, 1, cached_tokens=60, failed=1, failed_input_tokens=100),
        Counted(second, 1, 100, 40, 1, 1, 0, cached_tokens=30),
    ]
    assert [m.late for m in await read_minutes(db, ["a", "b"], HOUR, until, target=5)] == [0, 0]
    assert await read_minutes(db, ["a"], first + timedelta(minutes=1), until, target=5) == []
    assert await read_minutes(db, ["b"], HOUR, second, target=5) == [Counted(first, 1, 100, 40, 1, 0, 0, 30)]

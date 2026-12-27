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
from app.services.model_minutes import collected_until, read_mark, read_minutes, save_collected_until

NOW = datetime(2026, 12, 22, 15, tzinfo=UTC)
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
                start=start,
                end=start + timedelta(seconds=call["took"]),
                first=first,
                model=call["model"],
                status=call["status"],
                cache=call["cache"],
                input=tokens[0],
                output=tokens[1],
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
    """All that is due, piece by piece. Whether there was anything."""
    pieces = 0
    while await job.collect_next(db, db, now, minutes=10):
        pieces += 1
    return pieces > 0


@pytest.fixture
def sessions(db, monkeypatch):
    @asynccontextmanager
    async def session():
        yield db

    monkeypatch.setattr(job, "async_session_factory", session)
    monkeypatch.setattr(job, "litellm_session_factory", session)
    monkeypatch.setattr(job, "_now", lambda: NOW)


async def before(db, model, requests, minute=HOUR - timedelta(minutes=1)):
    """A minute that is in already."""
    counts = dict(requests=requests, input_tokens=requests, output_tokens=requests, known=requests)
    nothing = dict.fromkeys(("cached_tokens", "failed", "failed_input_tokens", "unanswered"), 0)
    db.add(Row(model=model, minute=minute, **counts, **nothing, late=NONE_LATE))
    await db.commit()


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


def ending(every, wanted, at=AT):
    """Calls that are looked into, or not, when one in ``every`` is: those that end in the first part of 37 seconds."""
    return [call(first=1, took=s) for s in range(2, 60) if ((at.timestamp() + s) % 37 * every < 37) is wanted]


async def test_a_busy_model_tells_its_cache_from_some_of_its_calls(db, logs):
    """The rest of the log is not opened, as that is what the reading costs. Ten minutes share one rate."""
    await before(db, "glm-5", 600)  # one in three is enough
    later = AT + timedelta(minutes=5)
    for at, cached in ((AT, 60), (later, 100)):
        first, *_, last = ending(3, True, at)
        await logs(first, at=at, tokens=(100, 1), cached=cached)
        await logs(last, at=at, tokens=(300, 1), cached=cached)
    for one in ending(3, False)[:3]:
        await logs(one, tokens=(1000, 1), cached=0)
    await logs(ending(3, False, later)[0], at=later, tokens=(1000, 1), cached=0)
    await logs(failed("503", "ServiceUnavailableError") | {"took": ending(3, False)[0]["took"]}, tokens=(5000, 0))
    assert await collect(db)
    found = (
        await db.execute(
            select(Row.requests, Row.input_tokens, Row.cached_tokens, Row.unanswered)
            .where(Row.minute >= HOUR)
            .order_by(Row.minute)
        )
    ).all()
    # 320 of the 800 tokens that were looked at came from the cache. A call that failed tells nothing of it.
    assert found == [(6, 8400, 1360, 1), (3, 1400, 560, 0)]


async def test_a_quiet_model_beside_a_busy_one_is_counted_in_full(db, logs):
    await before(db, "glm-5", 5000)
    await before(db, "quiet", 200)
    for n in range(12):
        await logs(call(first=1, took=3 * n + 2, model="quiet"), cached=n)
        await logs(call(first=1, took=3 * n + 2, model="new"), cached=n)
    assert await collect(db)
    cached = await db.execute(select(Row.model, Row.cached_tokens).where(Row.minute >= HOUR).order_by(Row.model))
    assert cached.all() == [("new", 66), ("quiet", 66)]


async def test_how_busy_a_model_is_comes_from_the_hour_before(db, logs):
    await before(db, "glm-5", 9000, HOUR - timedelta(hours=1, minutes=1))
    await before(db, "glm-5", 9000, HOUR + timedelta(minutes=30))
    for n in range(12):
        await logs(call(first=1, took=3 * n + 2), cached=n)
    assert await job.collect_next(db, db, NOW, minutes=10) and await job.collect_next(db, db, NOW, minutes=10)
    assert await db.scalar(select(Row.cached_tokens).where(Row.minute == AT.replace(second=0))) == 66


async def test_a_busy_model_without_a_call_that_was_looked_into(db, logs):
    await before(db, "glm-5", 600)
    await logs(ending(3, False)[0], cached=90)
    assert await collect(db)
    assert await db.scalar(select(Row.cached_tokens).where(Row.minute >= HOUR)) == 0


async def test_a_session_in_another_time_zone(db, logs):
    await db.execute(text("SET TIME ZONE 'Asia/Kolkata'"))
    await logs(call(first=1), at=HOUR)
    await logs(call(first=1), at=HOUR + timedelta(minutes=59, seconds=59))
    assert await collect(db)
    assert [row[1] for row in await rows(db)] == [HOUR, HOUR + timedelta(minutes=59)]
    assert await collected_until(db) == HOUR + timedelta(hours=1)


# ─── Which minutes are next ───────────────────────────────────


async def test_the_first_time_it_goes_back_one_day(db, logs):
    await db.execute(text("DELETE FROM custom_portal_settings"))
    begin = NOW - timedelta(days=1)
    await logs(call(first=1), at=begin)
    await logs(call(first=1), at=begin - timedelta(seconds=1))
    assert await collected_until(db) is None
    assert await collect(db)
    assert [row[1] for row in await rows(db)] == [begin]
    assert await collected_until(db) == HOUR + timedelta(hours=1)


async def test_ten_minutes_are_read_once_they_are_over_for_an_hour(db, logs):
    ten = timedelta(minutes=10)
    assert not await collect(db, HOUR + ten + timedelta(minutes=59, seconds=59))
    assert await read_mark(db) == HOUR
    assert await collect(db, HOUR + ten + timedelta(hours=1))
    assert await read_mark(db) == HOUR + ten
    assert not await collect(db, HOUR + ten + timedelta(hours=1))


async def test_a_piece_is_saved_with_the_mark_that_it_is_in(db, logs):
    await logs(call(first=1), at=HOUR + timedelta(minutes=2))
    await logs(call(first=1), at=HOUR + timedelta(minutes=5))
    assert await job.collect_next(db, db, NOW, minutes=5)
    await db.rollback()
    assert [row[1] for row in await rows(db)] == [HOUR + timedelta(minutes=2)]
    assert await read_mark(db) == HOUR + timedelta(minutes=5)


async def test_a_screen_is_told_of_whole_hours_only(db, logs):
    await save_collected_until(db, HOUR + timedelta(minutes=50))
    assert await collected_until(db) == HOUR
    assert await job.collect_next(db, db, NOW, minutes=10)
    assert await collected_until(db) == HOUR + timedelta(hours=1)


async def test_the_same_hour_twice_gives_the_same(db, logs):
    await logs(call(first=4))
    assert await collect(db)
    once = await rows(db)
    await save_collected_until(db, HOUR)
    assert await collect(db)
    assert await rows(db) == once and len(once) == 1


async def test_after_a_long_break_it_goes_on_with_what_is_still_kept(db, logs):
    await save_collected_until(db, NOW - timedelta(days=50))
    begin = NOW - timedelta(days=30)
    await logs(call(first=1), at=begin + timedelta(minutes=5))
    assert await job.collect_next(db, db, NOW, minutes=10)
    assert len(await rows(db)) == 1
    assert await read_mark(db) == begin + timedelta(minutes=10)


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


async def test_a_missing_log_table_is_told_and_tried_again(db, sessions, caplog):
    assert await job.turn(0) == (0, 300)
    assert "LiteLLM_SpendLogs" in caplog.text and "Traceback" not in caplog.text


async def test_it_goes_on_after_a_short_rest_while_there_is_more(db, logs, sessions):
    await save_collected_until(db, HOUR + timedelta(minutes=40))
    await db.commit()
    assert [await job.turn(0) for _ in range(3)] == [(0, 1), (0, 1), (0, 300)]
    assert await collected_until(db) == HOUR + timedelta(hours=1)


# ─── A database that is busy ──────────────────────────────────


@pytest.mark.parametrize(
    ("size", "took", "then"),
    [
        (0, 21, (1, 21)), (1, 60, (2, 60)), (3, 59, (3, 59)),  # less at once, and a rest as long as the work
        (0, 12, (0, 12)), (2, 12, (2, 12)),
        (3, 4, (2, 4)), (1, 0.2, (0, 1)), (0, 0.2, (0, 1)),  # more again
    ],
)  # fmt: skip
async def test_how_much_is_read_at_once_follows_how_long_it_took(sessions, monkeypatch, size, took, then):
    clock, asked = [100.0], []

    async def read(_db, _litellm_db, _now, minutes):
        asked.append(minutes)
        clock[0] += took
        return True

    monkeypatch.setattr(job, "collect_next", read)
    monkeypatch.setattr(job, "_clock", lambda: clock[0])
    next_size, rest = await job.turn(size)
    assert (next_size, round(rest, 3)) == then and asked == [(10, 5, 2, 1)[size]]


async def test_what_took_too_long_is_read_in_smaller_pieces(db, logs, sessions, monkeypatch, caplog):
    """Else it would start again and again, and never get on."""
    await logs(call(first=1), at=HOUR + timedelta(minutes=1))
    await db.commit()
    count_them, asked = job._count, []

    async def slow(litellm_db, start, end, every):
        asked.append((end - start) / timedelta(minutes=1))
        if end - start > timedelta(minutes=2):
            await litellm_db.execute(text("SET LOCAL statement_timeout = '20ms'"))
            await litellm_db.execute(text("SELECT pg_sleep(1)"))
        return await count_them(litellm_db, start, end, every)

    monkeypatch.setattr(job, "_count", slow)
    size = 0
    for _ in range(3):
        size, rest = await job.turn(size)
        assert rest == 1
        await db.rollback()
    assert asked == [10, 5, 2]
    assert await read_mark(db) == HOUR + timedelta(minutes=2) and len(await rows(db)) == 1
    assert not caplog.records


async def test_when_even_one_minute_takes_too_long_it_waits(db, logs, sessions, monkeypatch, caplog):
    async def slow(litellm_db, *_):
        await litellm_db.execute(text("SET LOCAL statement_timeout = '20ms'"))
        await litellm_db.execute(text("SELECT pg_sleep(1)"))

    monkeypatch.setattr(job, "_count", slow)
    assert await job.turn(3) == (3, 300)
    assert "statement timeout" in caplog.text


async def test_the_log_is_read_on_one_core_and_not_for_long(db, logs):
    await db.execute(text("SET max_parallel_workers_per_gather = 2"))
    await db.commit()
    seen, execute = [], db.execute

    async def watched(statement, *args, **kwargs):
        if "LiteLLM_SpendLogs" in str(statement):
            for name in ("max_parallel_workers_per_gather", "statement_timeout"):
                seen.append((await execute(text(f"SHOW {name}"))).scalar())
        return await execute(statement, *args, **kwargs)

    db.execute = watched
    try:
        assert await job.collect_next(db, db, NOW, minutes=10)
    finally:
        del db.execute
    assert seen == ["0", "1min"]


async def test_a_connection_that_went_dead_does_not_hold_the_turn(db, sessions, monkeypatch, caplog):
    """The driver waits for an answer even when it is told to stop, and once more to close."""
    answered = asyncio.Event()

    async def dead(*_):
        try:
            await answered.wait()
        except asyncio.CancelledError:
            await answered.wait()

    monkeypatch.setattr(job, "collect_next", dead)
    monkeypatch.setattr(job, "TOO_LONG", 0.05)
    turn = asyncio.create_task(job.turn(0))
    done, _ = await asyncio.wait({turn}, timeout=2)
    answered.set()
    assert done and turn.result() == (0, 300)
    assert "TimeoutError" in caplog.text


async def test_a_worker_that_is_told_to_stop_stops_the_reading_too(db, sessions, monkeypatch):
    started, stopped = asyncio.Event(), asyncio.Event()

    async def long(*_):
        started.set()
        try:
            await asyncio.sleep(3600)
        finally:
            stopped.set()

    monkeypatch.setattr(job, "collect_next", long)
    turn = asyncio.create_task(job.turn(0))
    await started.wait()
    turn.cancel()
    await asyncio.wait({turn})
    await asyncio.wait_for(stopped.wait(), 1)


async def test_the_portal_takes_the_lock_from_a_worker_that_went_silent(db, logs, monkeypatch):
    await logs(call(first=1))
    allowed = set()

    async def look(session, *_):
        allowed.add(await session.scalar(text("SHOW idle_in_transaction_session_timeout")))
        return []

    monkeypatch.setattr(job, "_count", look)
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

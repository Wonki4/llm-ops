"""What the gateway and LiteLLM each added between two moments, side by side."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.db.models.custom_model_spend import CustomModelSpend
from app.jobs import compare_spend
from app.jobs.compare_spend import Difference, differences, ledger_since, litellm_between
from tests.conftest import KEY1, KEY2

DOLLAR = 10**9
AT = datetime(2026, 12, 22, 3, tzinfo=UTC)


def dollars(**amounts):
    return {("key", deployment): round(amount * DOLLAR) for deployment, amount in amounts.items()}


def test_equal_amounts_print_nothing():
    before, after = dollars(d1=5), dollars(d1=7.5, d2=1)
    assert differences(before, after, dollars(d1=2.5, d2=1)) == []
    # A cent, or one percent, is what rounding and the last minute can make.
    assert differences({}, dollars(d1=0.009, d2=100), dollars(d2=100.9)) == []


def test_a_difference_names_the_key_and_the_deployment():
    found = differences(dollars(d1=5, d2=5), dollars(d1=8, d2=5.5), dollars(d1=1, d2=2))
    assert found == [
        Difference("key", "d1", 3 * DOLLAR, 1 * DOLLAR),
        Difference("key", "d2", DOLLAR // 2, 2 * DOLLAR),
    ]


def test_calls_that_went_around_the_gateway_show_up():
    assert differences({}, {}, {("other", "d1"): DOLLAR}) == [Difference("other", "d1", 0, DOLLAR)]
    assert differences({}, {("other", "d1"): DOLLAR}, {}) == [Difference("other", "d1", DOLLAR, 0)]


@pytest.fixture
async def logs(db):
    await db.execute(
        text(
            'CREATE TEMP TABLE "LiteLLM_SpendLogs"'
            '(api_key text, model_id text, spend float8, "startTime" timestamp(3), "endTime" timestamp(3))'
        )
    )

    async def add(key, deployment, spend, end, took=timedelta(seconds=5)):
        end = end.replace(tzinfo=None)
        await db.execute(
            text('INSERT INTO "LiteLLM_SpendLogs" VALUES (:key, :deployment, :spend, :start, :end)'),
            dict(key=key, deployment=deployment, spend=spend, start=end - took, end=end),
        )

    return add


async def test_a_call_counts_when_it_ended_between_the_two_moments(db, logs):
    await logs(KEY1, "d1", 1, AT - timedelta(seconds=1))
    await logs(KEY1, "d1", 2, AT + timedelta(seconds=1), took=timedelta(minutes=9))
    await logs(KEY1, "d1", 4, AT + timedelta(minutes=30))
    await logs(KEY1, None, 8, AT + timedelta(minutes=30))
    await logs(KEY1, "d1", 16, AT + timedelta(hours=1))
    assert await litellm_between(db, AT, AT + timedelta(hours=1)) == {(KEY1, "d1"): 6 * DOLLAR, (KEY1, ""): 8 * DOLLAR}


def spent(month, key, nanos, model="A", user_id=""):
    counts = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
    who = dict(month=month, key_hash=key, user_id=user_id, team_id="", model=model, deployment_id="d1")
    return CustomModelSpend(**who, nanos=nanos, **dict.fromkeys(counts, 1))


async def test_the_ledger_goes_on_over_the_turn_of_a_month(db):
    db.add_all([spent("2026-11", KEY1, 1), spent("2026-12", KEY1, 2), spent("2026-12", KEY1, 4, model="B")])
    db.add_all([spent("2027-01", KEY1, 8), spent("2026-12", KEY2, 16, user_id="HONG")])
    await db.flush()
    assert await ledger_since(db, "2026-12") == {(KEY1, "d1"): 14, (KEY2, "d1"): 16}


async def test_start_and_end_tell_what_differs(db, logs, monkeypatch):
    clock = [AT]
    monkeypatch.setattr(compare_spend, "_now", lambda: clock[0])
    db.add(spent("2026-12", KEY1, 5 * DOLLAR))
    await db.flush()
    started = await compare_spend.start(db)

    db.add_all([spent("2026-12", KEY1, 2 * DOLLAR, model="B"), spent("2026-12", KEY2, DOLLAR)])
    await db.flush()
    await logs(KEY1, "d1", 3, AT + timedelta(hours=2))
    await logs(KEY2, "d1", 1, AT + timedelta(hours=2))
    clock[0] = AT + timedelta(days=1)
    out = await compare_spend.end(db, db, started)
    assert "2026-12-22 03:00 to 2026-12-23 03:00 UTC: gateway $3.00, LiteLLM $4.00" in out
    assert "1 of 2 pairs" in out
    row = next(line for line in out.splitlines() if KEY1[:12] in line)
    assert row.split() == ["$2.00", "$3.00", "-$1.00", KEY1[:12], "hong-1", "d1"]
    assert KEY2[:12] not in out

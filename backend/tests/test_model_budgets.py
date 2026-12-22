"""What is spent per month: when a month starts, writing it down once, and adding it up."""

import asyncio
import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.db.models.custom_model_spend import CustomModelSpend, CustomSpendBatch
from app.services.model_budgets import SpendRow, Subject, add_spend, months, spend_of
from tests.conftest import KEY1, KEY2, KEY3, person, sign_in

GONE = "9" * 64
DOLLAR = 10**9
TABLES = [CustomModelSpend.__table__, CustomSpendBatch.__table__]


def spent(key_hash, user_id, team_id, dollars, model="glm-5", deployment="d1", month="2026-12"):
    return SpendRow(month, key_hash, user_id, team_id, model, deployment, round(dollars * DOLLAR), 1, 10, 20, 30, 40)


@pytest.fixture
async def engine():
    url = os.environ.get("RATE_LIMIT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set RATE_LIMIT_TEST_DATABASE_URL to a throwaway PostgreSQL to exercise the queries")
    engine = create_async_engine(url)
    yield engine
    await engine.dispose()


async def rows(db):
    return {
        (r.key_hash, r.user_id, r.team_id, r.model): r
        for r in await db.scalars(select(CustomModelSpend).execution_options(populate_existing=True))
    }


# ─── Months ───────────────────────────────────────────────────


def test_a_month_starts_on_the_first_in_korea():
    turn = datetime(2026, 12, 31, 15, tzinfo=UTC)
    assert months(turn - timedelta(seconds=1))[0] == ("2026-12", 1798729200)
    assert [name for name, _ in months(turn)] == ["2027-01", "2027-02", "2027-03"]


# ─── Writing ──────────────────────────────────────────────────


async def test_a_batch_sent_again_adds_nothing(db):
    batch = [spent(KEY2, "HONG", "", 1.5)]
    assert await add_spend(db, db, "one", batch) is True
    assert await add_spend(db, db, "one", batch) is False
    row = (await rows(db))[KEY2, "HONG", "", "glm-5"]
    assert (row.nanos, row.requests) == (1_500_000_000, 1)
    assert (row.input_tokens, row.output_tokens, row.cache_read_tokens, row.cache_write_tokens) == (10, 20, 30, 40)
    assert await add_spend(db, db, "two", batch) is True
    row = (await rows(db))[KEY2, "HONG", "", "glm-5"]
    assert (row.nanos, row.requests, row.cache_write_tokens) == (3_000_000_000, 2, 80)


async def test_two_sends_at_the_same_moment_add_once(engine):
    async with engine.begin() as conn:
        for table in TABLES:
            await conn.run_sync(table.create)
    try:

        async def send(number):
            async with AsyncSession(engine) as db:
                return await add_spend(db, db, number, [spent(f"{i:064x}", "HONG", "", 1) for i in range(300)])

        assert sorted(await asyncio.gather(send("same"), send("same"), send("other"))) == [False, True, True]
        async with AsyncSession(engine) as db:
            assert await spend_of(db, "2026-12", [Subject("user", user_id="HONG")]) == {
                Subject("user", user_id="HONG"): {"glm-5": 600 * DOLLAR}
            }
    finally:
        async with engine.begin() as conn:
            for table in TABLES:
                await conn.run_sync(table.drop)


async def test_an_unknown_owner_is_filled_in(db):
    await add_spend(db, db, "one", [spent(KEY1, None, None, 1), spent(KEY1, "HONG", "team-x", 2)])
    assert {k: r.nanos for k, r in (await rows(db)).items()} == {(KEY1, "HONG", "team-x", "glm-5"): 3 * DOLLAR}


async def test_a_deleted_key_is_recorded_without_an_owner(db):
    await add_spend(db, db, "one", [spent(GONE, None, None, 1)])
    assert list(await rows(db)) == [(GONE, "", "", "glm-5")]


async def test_an_odd_name_does_not_stop_the_batch(db):
    odd = [spent(KEY2, "HONG", "", 1, model=m, deployment="d\x001" * 200) for m in ("a\x00b", "x" * 5000, "glm-5")]
    await add_spend(db, db, "one", odd)
    assert [model for *_, model in sorted(await rows(db))] == ["ab", "glm-5", "x" * 256]


async def test_batch_numbers_older_than_a_day_go_away(db):
    now = datetime.now(UTC)
    db.add_all(
        [
            CustomSpendBatch(id="old", received_at=now - timedelta(hours=25)),
            CustomSpendBatch(id="recent", received_at=now - timedelta(hours=23)),
        ]
    )
    await db.commit()
    await add_spend(db, db, "new", [])
    assert set(await db.scalars(select(CustomSpendBatch.id))) == {"recent", "new"}


# ─── Adding up ────────────────────────────────────────────────


async def test_personal_and_team_keys_add_up_apart(db):
    used = [spent(KEY2, "HONG", "", 30), spent(GONE, "HONG", "", 25), spent(KEY1, "HONG", "team-x", 40)]
    await add_spend(db, db, "one", used)
    asked = [
        Subject("user", user_id="HONG"),
        Subject("team_user", "team-x", "HONG"),
        Subject("key", key_hash=KEY2),
        Subject("team", "team-x"),
    ]
    found = await spend_of(db, "2026-12", asked)
    assert [found[s]["glm-5"] // DOLLAR for s in asked] == [55, 40, 30, 40]


async def test_only_the_month_the_subject_and_its_models_count(db):
    await add_spend(
        db,
        db,
        "one",
        [
            spent(KEY1, "HONG", "team-x", 1),
            spent(KEY1, "HONG", "team-x", 2, deployment="d2"),
            spent(KEY1, "HONG", "team-x", 4, model="qwen"),
            spent(KEY3, "KIM", "team-x", 8),
            spent(KEY1, "HONG", "team-y", 16),
            spent(KEY1, "HONG", "team-x", 32, month="2026-11"),
        ],
    )
    member, other = Subject("team_user", "team-x", "HONG"), Subject("team_user", "team-y", "KIM")
    team = Subject("team", "team-x")
    found = await spend_of(db, "2026-12", [member, other, team])
    assert found == {
        member: {"glm-5": 3 * DOLLAR, "qwen": 4 * DOLLAR},
        other: {},
        team: {"glm-5": 11 * DOLLAR, "qwen": 4 * DOLLAR},
    }


# ─── The gateway ──────────────────────────────────────────────


async def test_a_gateway_writes_its_batch_once(gateway, db):
    sign_in(person("nobody"), db)
    batch = {"id": "one", "rows": [spent(KEY2, None, None, 2), spent(KEY1, "HONG", "team-x", 3)]}
    assert (await gateway.post("/api/external/spend", json=batch)).json() == {"added": True}
    assert (await gateway.post("/api/external/spend", json=batch)).json() == {"added": False}
    assert {k: r.nanos for k, r in (await rows(db)).items()} == {
        (KEY2, "HONG", "", "glm-5"): 2 * DOLLAR,
        (KEY1, "HONG", "team-x", "glm-5"): 3 * DOLLAR,
    }


async def test_totals_come_in_the_order_they_were_asked(gateway, db):
    sign_in(person("nobody"), db)
    await add_spend(db, db, "one", [spent(KEY2, "HONG", "", 55), spent(KEY2, "HONG", "", 5, model="qwen")])
    hong = {"scope": "user", "team_id": "", "user_id": "HONG", "key_hash": ""}
    asked = [hong | {"model": m} for m in ("glm-5", "*", "nobody-used-it")]
    asked.append({"scope": "team", "team_id": "team-x", "user_id": "", "key_hash": "", "model": "*"})
    answer = await gateway.post("/api/external/spend-totals", json={"month": "2026-12", "totals": asked})
    assert answer.json() == {"nanos": [55 * DOLLAR, 60 * DOLLAR, 0, 0]}
    answer = await gateway.post("/api/external/spend-totals", json={"month": "2027-01", "totals": asked[:1]})
    assert answer.json() == {"nanos": [0]}


@pytest.mark.parametrize(
    ("path", "asked"),
    [
        ("spend", {"id": "", "rows": []}),
        ("spend", {"id": "one", "rows": [["2026-12", KEY1]]}),
        ("spend-totals", {"month": "2026-12", "totals": [{"scope": "organization", "model": "glm-5"}]}),
        ("spend-totals", {"month": "2026-12", "totals": [{"scope": "key", "key_hash": KEY1, "model": "a"}] * 1001}),
    ],
)
async def test_requests_that_make_no_sense_are_refused(gateway, path, asked):
    sign_in(person("nobody"))
    assert (await gateway.post(f"/api/external/{path}", json=asked)).status_code == 422

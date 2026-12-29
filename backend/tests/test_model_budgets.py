"""What was spent: writing it down once, per month, day and hour, and adding it up for a window."""

import asyncio
import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.db.models import CustomModelSpend, CustomModelSpendDay, CustomModelSpendHour, CustomSpendBatch
from app.services.budget_periods import MONTH, window
from app.services.model_budgets import SpendRow, Subject, add_spend, spend_of, spent_in
from tests.conftest import KEY1, KEY2, KEY3, person, sign_in

GONE = "9" * 64
DOLLAR = 10**9
MODELS = [CustomModelSpend, CustomModelSpendDay, CustomModelSpendHour, CustomSpendBatch]
TABLES = [model.__table__ for model in MODELS]
NOW = datetime(2026, 12, 23, 5, 30, tzinfo=UTC)  # Wednesday, 14:30 in Seoul
DECEMBER = window(MONTH, None, NOW)


def spent(key_hash, user_id, team_id, dollars, model="glm-5", deployment="d1", at=NOW):
    nanos = round(dollars * DOLLAR)
    return SpendRow(int(at.timestamp()), key_hash, user_id, team_id, model, deployment, nanos, 1, 10, 20, 30, 40)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The days these tests are about are long gone when they run, and their rows would be cleared away."""
    now = [NOW]
    monkeypatch.setattr("app.services.model_budgets._now", lambda: now[0])
    return now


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
            assert await spend_of(db, DECEMBER, [Subject("user", user_id="HONG")]) == {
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


async def test_an_answer_counts_for_the_day_and_the_hour_in_seoul(db):
    midnight = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
    ended = [midnight + timedelta(minutes=m) for m in (-15, 0, 45, 60)]
    batch = [spent(KEY2, "HONG", "", 1, at=at, deployment=f"d{i}") for i, at in enumerate(ended)]
    await add_spend(db, db, "one", batch)
    await add_spend(db, db, "two", batch[1:2])
    found = {}
    for table in (CustomModelSpendDay, CustomModelSpendHour):
        rows = await db.scalars(select(table).order_by(table.start))
        found[table] = [(r.start.astimezone(UTC), r.nanos // DOLLAR) for r in rows]
    hour, day = timedelta(hours=1), timedelta(days=1)
    assert found[CustomModelSpendDay] == [(midnight - day, 1), (midnight, 4)]
    assert found[CustomModelSpendHour] == [(midnight - hour, 1), (midnight, 3), (midnight + hour, 1)]


async def test_what_costs_nothing_is_only_kept_per_month(db):
    await add_spend(db, db, "one", [spent(KEY2, "HONG", "", 0), spent(KEY2, "HONG", "", 1, model="qwen")])
    assert sorted(await db.scalars(select(CustomModelSpend.model))) == ["glm-5", "qwen"]
    for table in (CustomModelSpendDay, CustomModelSpendHour):
        assert list(await db.scalars(select(table.model))) == ["qwen"]


async def test_a_team_has_rows_of_its_own_for_days_and_hours(db):
    """Weeks of a large team would otherwise be the rows of all its keys, far too many to add up in time."""
    batch = [
        spent(KEY1, "HONG", "team-x", 1),
        spent(KEY3, "KIM", "team-x", 2),
        spent(KEY1, "HONG", "team-x", 4, model="qwen"),
        spent(KEY2, "HONG", "", 8),
    ]
    await add_spend(db, db, "one", batch)
    await add_spend(db, db, "two", batch[:1])
    for table, period in ((CustomModelSpendDay, "1d"), (CustomModelSpendHour, "1h")):
        rows = await db.execute(select(table.model, table.team_id, table.user_id, table.nanos).filter_by(key_hash=""))
        assert sorted(rows) == [("glm-5", "team-x", "", 4 * DOLLAR), ("qwen", "team-x", "", 4 * DOLLAR)]
        await db.execute(delete(table).where(table.key_hash != ""))
        team, member = Subject("team", "team-x"), Subject("team_user", "team-x", "HONG")
        found = await spend_of(db, window(period, None, NOW), [team, member])
        assert list(found.values()) == [{"glm-5": 4 * DOLLAR, "qwen": 4 * DOLLAR}, {}]


async def test_old_days_and_hours_go_away_while_new_ones_are_written(db, clock):
    ages = [timedelta(0), timedelta(hours=40), timedelta(days=3), timedelta(days=99), timedelta(days=102)]
    for i, age in enumerate(ages):
        clock[0] = NOW - age
        await add_spend(db, db, f"old {i}", [spent(KEY2, "HONG", "", 1, at=NOW - age)])
    clock[0] = NOW
    await add_spend(db, db, "new", [])
    for table, left in ((CustomModelSpendDay, [1, 3, 4, 100]), (CustomModelSpendHour, [0, 2])):
        starts = await db.scalars(select(table.start))
        assert sorted(round((NOW - start) / timedelta(days=1)) for start in starts) == left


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
    found = await spend_of(db, DECEMBER, asked)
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
            spent(KEY1, "HONG", "team-x", 32, at=NOW - timedelta(days=30)),
        ],
    )
    member, other = Subject("team_user", "team-x", "HONG"), Subject("team_user", "team-y", "KIM")
    team = Subject("team", "team-x")
    found = await spend_of(db, DECEMBER, [member, other, team])
    assert found == {
        member: {"glm-5": 3 * DOLLAR, "qwen": 4 * DOLLAR},
        other: {},
        team: {"glm-5": 11 * DOLLAR, "qwen": 4 * DOLLAR},
    }


async def test_every_period_adds_up_its_own_time(db):
    hours_ago = {1: 0, 2: 2, 4: 5, 8: 24, 16: 48, 32: 72, 64: 480}
    batch = [spent(KEY1, "HONG", "team-x", dollars, at=NOW - timedelta(hours=h)) for dollars, h in hours_ago.items()]
    await add_spend(db, db, "one", [*batch, spent(KEY2, "HONG", "", 128)])
    member, team = Subject("team_user", "team-x", "HONG"), Subject("team", "team-x")
    key, person_ = Subject("key", key_hash=KEY1), Subject("user", user_id="HONG")
    since = NOW.date() - timedelta(days=3)
    expected = {"1h": 1, "3h": 3, "12h": 3, "1d": 7, "7d": 31, "5d": 63, MONTH: 127}
    for period, dollars in expected.items():
        of_window = await spend_of(db, window(period, since, NOW), [member, team, key, person_])
        assert [of_window[s].get("glm-5", 0) // DOLLAR for s in (member, team, key, person_)] == [dollars] * 3 + [128]


async def test_windows_are_added_up_together(db):
    yesterday = NOW - timedelta(days=1)
    await add_spend(db, db, "one", [spent(KEY1, "HONG", "team-x", 1), spent(KEY1, "HONG", "team-x", 2, at=yesterday)])
    team, day = Subject("team", "team-x"), window("1d", None, NOW)
    found = await spent_in(db, [(team, day), (team, DECEMBER), (team, day)])
    assert found == {(team, day): {"glm-5": DOLLAR}, (team, DECEMBER): {"glm-5": 3 * DOLLAR}}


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
    hong = {"window": DECEMBER.id, "scope": "user", "team_id": "", "user_id": "HONG", "key_hash": ""}
    asked = [hong | {"model": m} for m in ("glm-5", "*", "nobody-used-it")]
    asked.append({"window": DECEMBER.id, "scope": "team", "team_id": "team-x", "model": "*"})
    asked += [hong | {"window": window, "model": "glm-5"} for window in ("1mo@2027-01-01T00", "1d@2026-12-23T00")]
    answer = await gateway.post("/api/external/spend-totals", json={"totals": asked})
    nanos = [55 * DOLLAR, 60 * DOLLAR, 0, 0, 0, 55 * DOLLAR]
    assert answer.json() == {"nanos": nanos, "knows_left_out": True}


async def test_the_total_of_all_models_but_some(gateway, db):
    """The gateways name what they leave out, and learn that this backend understood it."""
    sign_in(person("nobody"), db)
    batch = [spent(KEY2, "HONG", "", dollars, model) for model, dollars in (("glm-5", 5), ("a/b:c", 7), ("한글", 11))]
    await add_spend(db, db, "one", batch)
    hong = {"window": DECEMBER.id, "scope": "user", "user_id": "HONG"}
    names = ["*", '*["glm-5"]', '*["a/b:c","한글"]', '*["other"]', '*["glm-5","a/b:c","한글"]', "*[", '*{"a":1}']
    answer = await gateway.post("/api/external/spend-totals", json={"totals": [hong | {"model": m} for m in names]})
    assert answer.json() == {"nanos": [n * DOLLAR for n in (23, 18, 5, 23, 0, 0, 0)], "knows_left_out": True}


OF_KEY = {"window": DECEMBER.id, "scope": "key", "key_hash": KEY1, "model": "a"}


@pytest.mark.parametrize(
    ("path", "asked"),
    [
        ("spend", {"id": "", "rows": []}),
        ("spend", {"id": "one", "rows": [[1798000000, KEY1]]}),
        ("spend-totals", {"totals": [OF_KEY | {"scope": "organization"}]}),
        ("spend-totals", {"totals": [OF_KEY] * 1001}),
        ("spend-totals", {"totals": [OF_KEY | {"window": "2026-12"}]}),
    ],
)
async def test_requests_that_make_no_sense_are_refused(gateway, path, asked):
    sign_in(person("nobody"))
    assert (await gateway.post(f"/api/external/{path}", json=asked)).status_code == 422

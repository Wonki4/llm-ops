"""How full the budgets of people are, for one page of them and for finding everybody who is nearly out."""

import random
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import text

from app.clients.litellm import get_litellm_client
from app.db.models.custom_user import GlobalRole
from app.main import app
from app.services import model_budgets, people_budgets
from app.services.model_budgets import DOLLAR, SpendRow, Subject, add_spend
from app.services.people_budgets import count_people, crowded, list_people, people_rows
from tests.conftest import person, sign_in
from tests.test_subject_limits import budget, limit, litellm  # noqa: F401

AT = datetime(2026, 12, 28, 6, 30, tzinfo=UTC)  # a Monday, 15:30 in Seoul
EVERYONE = Subject("user")
ADMIN = person("ADMIN", GlobalRole.SUPER_USER)
PEOPLE = "/api/admin/limits/people"


def someone(user_id):
    return Subject("user", user_id=user_id)


def group(name):
    return Subject("group", name)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(model_budgets, "_now", lambda: AT)
    monkeypatch.setattr(people_budgets, "_now", lambda: AT)


async def known(db, user_id, models=("standard",), **values):
    """Someone in LiteLLM."""
    row = {"user_id": user_id, "models": list(models), "spend": 0.0} | values
    names = ", ".join(row)
    marks = ", ".join(f":{name}" for name in row)
    await db.execute(text(f'INSERT INTO "LiteLLM_UserTable"({names}) VALUES ({marks})'), row)
    await db.commit()


async def used(db, user_id, dollars, model="glm-5", team="", ago=timedelta()):
    row = SpendRow(
        int((AT - ago).timestamp()), "k" * 64, user_id, team, model, "d", round(dollars * DOLLAR), 1, 0, 0, 0, 0
    )
    await add_spend(db, db, uuid.uuid4().hex, [row])


async def row_of(db, user_id="A"):
    return (await people_rows(db, db, [user_id]))[user_id]


async def shares(db):
    return {c.user_id: round(c.share, 4) for c in await crowded(db, db)}


def shown(row, *names):
    return tuple(row[name] for name in names or ("spent", "budget", "model", "source", "group"))


# ─── Which budget applies ─────────────────────────────────────


async def test_the_default_the_group_and_the_own_value(db):
    await known(db, "A", ["standard", "dev"])
    await used(db, "A", 8)
    await budget(db, EVERYONE, "*", 10)
    assert shown(await row_of(db)) == (8, 10, "*", "default", None)
    assert await shares(db) == {"A": 0.8}
    await budget(db, group("dev"), "*", 50)
    assert shown(await row_of(db)) == (8, 50, "*", "group", "dev")
    assert await shares(db) == {}
    await budget(db, someone("A"), "*", 4)
    assert shown(await row_of(db)) == (8, 4, "*", "own", None)
    assert await shares(db) == {"A": 2}


async def test_the_largest_of_several_groups_counts(db):
    for user_id, models in {"A": ["dev", "ml"], "B": ["ml", "dev"], "C": ["dev"]}.items():
        await known(db, user_id, models)
        await used(db, user_id, 9)
    await budget(db, group("dev"), "*", 10)
    await budget(db, group("ml"), "*", 100)
    for user_id in "AB":
        assert shown(await row_of(db, user_id)) == (9, 100, "*", "group", "ml")
    assert await shares(db) == {"C": 0.9}


async def test_the_largest_is_by_what_a_day_allows(db):
    await known(db, "A", ["dev", "ml"])
    await used(db, "A", 4.5)
    await used(db, "A", 80, ago=timedelta(days=2))
    await budget(db, group("dev"), "*", 100)
    await budget(db, group("ml"), "*", 5, period="1d")
    assert shown(await row_of(db)) == (4.5, 5, "*", "group", "ml")
    assert await shares(db) == {"A": 0.9}


async def test_each_model_and_tpm_and_rpm_have_their_own_largest(db):
    await known(db, "A", ["dev", "ml"])
    await used(db, "A", 4)
    await budget(db, group("dev"), "*", 10)
    await budget(db, group("ml"), "*", 8)
    await budget(db, group("dev"), "glm-5", 3)
    await budget(db, group("ml"), "glm-5", 5)
    await limit(db, group("dev"), "*", tpm=500, rpm=5)
    await limit(db, group("ml"), "*", tpm=100, rpm=60)
    row = await row_of(db)
    assert shown(row) == (4, 5, "glm-5", "group", "ml")
    assert shown(row["total"], "spent", "budget", "source", "group") == (4, 10, "group", "dev")
    assert (row["tpm"], row["rpm"]) == (500, 60)
    assert await shares(db) == {"A": 0.8}


async def test_the_fullest_budget_is_the_one_shown(db):
    await known(db, "A")
    await used(db, "A", 2.7, "glm-5")
    await used(db, "A", 1, "qwen")
    await budget(db, EVERYONE, "*", 10)
    await budget(db, EVERYONE, "glm-5", 3)
    await budget(db, EVERYONE, "qwen", 2)
    row = await row_of(db)
    assert shown(row) == (2.7, 3, "glm-5", "default", None)
    assert row["share"] == pytest.approx(0.9)
    assert shown(row["total"], "spent", "budget", "source") == (3.7, 10, "default")
    assert await shares(db) == {"A": 0.9}


async def test_no_limit_of_ones_own(db):
    await known(db, "A")
    await used(db, "A", 9)
    await budget(db, EVERYONE, "*", 10)
    await budget(db, someone("A"), "*", None)
    row = await row_of(db)
    assert shown(row) == (9, None, "*", "own", None)
    assert (row["share"], row["period"]) == (None, None)
    assert await shares(db) == {}


async def test_a_budget_of_nothing_is_no_used_up_one(db):
    """Somebody set it so. A model that is off says nothing about the rest."""
    for name in ("A", "B"):
        await known(db, name)
        await used(db, name, 9)
    await budget(db, EVERYONE, "*", 10)
    await budget(db, EVERYONE, "qwen", 0)
    await budget(db, someone("B"), "*", 0)
    await budget(db, someone("B"), "glm-5", 10)
    assert shown(await row_of(db, "A")) == (9, 10, "*", "default", None)
    row = await row_of(db, "B")
    assert (shown(row), row["share"]) == ((9, 0, "*", "own", None), None)
    assert await shares(db) == {"A": 0.9}


async def test_nobody_set_anything(db):
    await known(db, "A")
    await used(db, "A", 3)
    row = await row_of(db)
    assert shown(row) == (3, None, "*", None, None)
    assert (row["tpm"], row["rpm"], row["own"], row["access"], row["name"]) == (None, None, False, True, None)
    assert await crowded(db, db) == []


async def test_the_old_budget_of_litellm(db):
    """It counts beside the new one, with the team keys in it. What is fuller stops the person first."""
    soon, over = datetime(2027, 1, 1), datetime(2026, 12, 28, 6)
    await known(db, "A", max_budget=100.0, spend=95.0, budget_reset_at=soon, budget_duration="1mo")
    await known(db, "B", max_budget=100.0, spend=95.0, budget_reset_at=over, budget_duration="1mo")
    await known(db, "C", max_budget=100.0, spend=120.0)
    await known(db, "D", max_budget=0.0, spend=1.0)
    for name in "ABCD":
        await used(db, name, 5)
    assert await shares(db) == {"C": 1.2, "A": 0.95}
    await budget(db, EVERYONE, "*", 10)
    row = await row_of(db, "A")
    assert shown(row) == (95, 100, "*", "litellm", None)
    assert shown(row["total"], "spent", "budget", "source") == (5, 10, "default")
    assert shown(await row_of(db, "B")) == (5, 10, "*", "default", None), "LiteLLM starts it again in a moment"
    assert shown(await row_of(db, "C")) == (120, 100, "*", "litellm", None)
    assert (await row_of(db, "D"))["share"] is None
    await budget(db, someone("A"), "*", 5)
    assert shown(await row_of(db, "A")) == (5, 5, "*", "own", None)
    assert await shares(db) == {"C": 1.2, "A": 1}


async def test_tpm_and_rpm_over_all_models(db):
    await known(db, "A", ["dev"], tpm_limit=7, rpm_limit=None)
    await known(db, "B")
    assert shown(await row_of(db, "A"), "tpm", "rpm", "source") == (7, None, "litellm")
    await limit(db, EVERYONE, "*", tpm=100, rpm=10)
    await limit(db, group("dev"), "*", tpm=500)
    await limit(db, EVERYONE, "glm-5", tpm=1)
    assert shown(await row_of(db, "A"), "tpm", "rpm", "source", "group") == (500, None, "group", "dev")
    assert shown(await row_of(db, "B"), "tpm", "rpm", "source", "own") == (100, 10, "default", False)
    await limit(db, someone("B"), "qwen", tpm=5)
    assert shown(await row_of(db, "B"), "tpm", "rpm", "source", "own") == (100, 10, "default", True)


# ─── What was spent ───────────────────────────────────────────


async def test_every_budget_has_its_own_period(db):
    await known(db, "A")
    for ago, dollars in ((0, 1), (1, 2), (6, 4), (30, 8), (24 * 5, 16)):
        await used(db, "A", dollars, ago=timedelta(hours=ago))
    # In Seoul it is 15:30 on Monday the 28th.
    for period, since, spent in (
        ("1mo", None, 31),
        ("7d", None, 7),
        ("1d", None, 7),
        ("10d", date(2026, 12, 25), 15),
        ("6h", None, 3),
        ("1h", None, 1),
    ):
        await db.execute(text("DELETE FROM custom_model_budget"))
        await budget(db, EVERYONE, "*", 1, period, since)
        assert shown(await row_of(db), "spent", "period") == (spent, period)
        assert await shares(db) == {"A": spent}
        await db.execute(text("DELETE FROM custom_model_budget"))
        await budget(db, someone("A"), "glm-5", 1, period, since)
        assert shown(await row_of(db), "spent", "period", "model") == (spent, period, "glm-5")
        assert await shares(db) == {"A": spent}


async def test_periods_side_by_side(db):
    await known(db, "A")
    await used(db, "A", 1, "glm-5")
    await used(db, "A", 7, "glm-5", ago=timedelta(days=3))
    await budget(db, EVERYONE, "*", 10, "1mo")
    await budget(db, EVERYONE, "glm-5", 1.2, "6h")
    row = await row_of(db)
    assert shown(row, "spent", "budget", "period") == (1, 1.2, "6h")
    assert row["window"]["end"] == "2026-12-28T18:00:00+09:00"
    await budget(db, someone("A"), "glm-5", 10, "7d")
    assert shown(await row_of(db), "spent", "budget", "period", "source") == (8, 10, "1mo", "default")


async def test_what_team_keys_spend_does_not_count(db):
    await known(db, "A")
    await used(db, "A", 50, team="team-x")
    await used(db, "A", 1)
    await budget(db, EVERYONE, "*", 10)
    await budget(db, EVERYONE, "glm-5", 5, "7d")
    assert shown(await row_of(db)) == (1, 5, "glm-5", "default", None)
    assert await shares(db) == {}


async def test_who_has_no_personal_access_is_not_out_of_budget(db):
    for name, models in (("A", []), ("B", ["no-default-models"]), ("C", ["all-proxy-models"])):
        await known(db, name, models)
    for name in ("A", "B", "C", "GONE", ""):
        await used(db, name, 20)
    await budget(db, EVERYONE, "*", 10)
    assert await shares(db) == {"C": 2}
    assert [(await row_of(db, name))["access"] for name in ("A", "B", "C", "GONE")] == [False, False, True, False]


@pytest.mark.parametrize("outside", [0, 0.4])
async def test_finding_everybody_agrees_with_looking_at_each(db, outside):
    """``outside`` is how many of the budgets of a model take it out of the total."""
    chance = random.Random(7)
    names = [f"P{i:03}" for i in range(300)]
    groups = ["dev", "ml", "ops"]
    rules = {(EVERYONE, "*", 10), (EVERYONE, "m1", 3), (EVERYONE, "m2", None), (EVERYONE, "m3", 0)}
    rules |= {(group("dev"), "*", 40), (group("dev"), "m1", 2), (group("ml"), "*", 45), (group("ops"), "m2", 4)}
    rules |= {(group("ops"), "*", 12), (group("ml"), "m1", 4), (group("ml"), "m2", None), (group("dev"), "m2", 1)}
    rules |= {
        (someone(name), chance.choice(["*", "m1", "m2"]), chance.choice([None, 0, 2, 6, 25]))
        for name in chance.sample(names, 60)
    }
    seen = set()
    for subject, model, dollars in sorted(rules, key=str):
        if (subject, model) not in seen:
            seen.add((subject, model))
            period, is_outside = chance.choice(["1mo", "7d", "1d", "6h"]), model != "*" and chance.random() < outside
            await budget(db, subject, model, dollars, period, outside=is_outside)
    for name in names:
        models = [*chance.sample(groups, chance.choice([0, 1, 2, 3])), "standard"]
        old = {"max_budget": 20.0, "spend": chance.uniform(0, 30)} if chance.random() < 0.2 else {}
        await known(db, name, models if chance.random() < 0.95 else ["no-default-models"], **old)
    rows = [
        SpendRow(int((AT - timedelta(hours=chance.choice([0, 3, 20, 90, 500]))).timestamp()), f"{i % 7}" * 64,
                 chance.choice(names), chance.choice(["", "", "", "team-x"]), chance.choice(["m1", "m2", "m3", "m4"]),
                 "d", round(chance.uniform(0, 4) * DOLLAR), 1, 0, 0, 0, 0)
        for i in range(2500)
    ]  # fmt: skip
    await add_spend(db, db, "batch", rows)
    each = await people_rows(db, db, names)
    expected = {
        name: row["share"] for name, row in each.items() if row["access"] and (row["share"] or 0) >= people_budgets.NEAR
    }
    found = await crowded(db, db)
    assert {c.user_id: c.share for c in found} == expected
    assert 50 < len(expected) < 290
    assert found == sorted(found, key=lambda c: (-c.share, c.user_id))


# ─── The list ─────────────────────────────────────────────────


@pytest.fixture
async def portal(client, db, litellm):  # noqa: F811
    app.dependency_overrides[get_litellm_client] = lambda: litellm
    sign_in(ADMIN, db)
    await db.execute(
        text(
            "INSERT INTO custom_users VALUES ('A','a@example.com','홍길동',NULL), "
            "('9001','lee_1@example.com','이영희','C')"
        )
    )
    for name, models in (("A", ["dev"]), ("B", ["standard"]), ("C", ["dev", "standard"]), ("D", ["standard"])):
        await known(db, name, models)
    await known(db, "OUT", ["no-default-models"])
    await budget(db, EVERYONE, "*", 10)
    for name, dollars in (("A", 8), ("B", 3), ("C", 12), ("D", 10), ("OUT", 30)):
        await used(db, name, dollars)
    await budget(db, someone("OUT"), "*", 5)
    await limit(db, someone("B"), "glm-5", tpm=5)
    return client


async def names(client, **params):
    answer = await client.get(PEOPLE, params=params)
    assert answer.status_code == 200, answer.text
    found = answer.json()
    ids = [item["user_id"] for item in found["items"]]
    assert "page" in params or found["total"] == len(ids)
    return ids


async def test_the_list_and_its_filters(portal):
    assert await names(portal) == ["A", "B", "C", "D"]
    assert await names(portal, state="near") == ["C", "D", "A"], "the fullest first"
    assert await names(portal, state="used_up") == ["C", "D"]
    assert await names(portal, state="own") == ["B", "OUT"], "also who has no access any more"
    assert await names(portal, group="dev") == ["A", "C"]
    assert await names(portal, group="dev", state="near") == ["C", "A"]
    assert await names(portal, group="standard", state="own") == ["B"]
    assert (await portal.get(PEOPLE, params={"state": "rich"})).status_code == 422


async def test_who_has_a_page_in_the_portal(portal):
    """Only A does. B and D never signed in, and the portal knows C under another id."""
    items = (await portal.get(PEOPLE)).json()["items"]
    assert [(i["user_id"], i["has_page"]) for i in items] == [("A", True), ("B", False), ("C", False), ("D", False)]


async def test_the_search_knows_ids_names_and_addresses(portal):
    for state in ({}, {"state": "near"}):
        assert await names(portal, search=" 길동 ", **state) == ["A"]
        assert await names(portal, search="LEE_1@", **state) == ["C"]
        assert await names(portal, search="a", **state) == (["C", "A"] if state else ["A", "C"])
        assert await names(portal, search="%", **state) == []
        assert await names(portal, search="_", **state) == ["C"]
    assert await names(portal, search="d", state="own") == []
    assert await names(portal, search="ou", state="own") == ["OUT"]


async def test_the_list_comes_in_pages(portal):
    for state, ids in ({}, "ABCD"), ({"state": "near"}, "CDA"), ({"state": "own"}, ["B", "OUT"]):
        answer = (await portal.get(PEOPLE, params={"page": 2, "page_size": 1, **state})).json()
        assert ([i["user_id"] for i in answer["items"]], answer["total"]) == ([ids[1]], len(ids))
        gone = (await portal.get(PEOPLE, params={"page": 9, "page_size": 1, **state})).json()
        assert (gone["items"], gone["total"]) == ([], len(ids))


async def test_a_row_of_the_list(portal):
    item = (await portal.get(PEOPLE, params={"search": "길동"})).json()["items"][0]
    window = {"period": "1mo", "start": "2026-12-01", "end": "2027-01-01"}
    total = {"spent": 8, "budget": 10, "period": "1mo", "window": window, "source": "default", "group": None}
    total |= {"raised_until": None}
    assert item == {
        "user_id": "A", "name": "홍길동", "access": True, "own": False, "tpm": None, "rpm": None, "share": 0.8,
        "model": "*", "total": total, "also_used_up": None, "has_page": True, **total,
    }  # fmt: skip


async def test_how_many_people_there_are_of_each_kind(portal, db):
    assert (await portal.get(f"{PEOPLE}/summary")).json() == {"near": 3, "used_up": 2, "own": 2}
    assert await count_people(db, db) == {"near": 3, "used_up": 2, "own": 2}


async def test_only_a_super_user_sees_people(portal, db):
    for user in (person("A"), person("LEAD")):
        sign_in(user, db)
        for path in (PEOPLE, f"{PEOPLE}/summary"):
            assert (await portal.get(path)).status_code == 403


async def test_more_people_than_a_question_can_name(db):
    """PostgreSQL takes 32,767 values at most."""
    people = "SELECT 'N' || lpad(i::text, 5, '0') AS id FROM generate_series(0, 39999) i"
    for statement in (
        f"""INSERT INTO "LiteLLM_UserTable"(user_id, models) SELECT id, '{{standard}}' FROM ({people}) p""",
        f"""INSERT INTO custom_model_spend SELECT '2026-12', '', id, '', 'glm-5', 'd',
            9::bigint * {DOLLAR}, 1, 0, 0, 0, 0
            FROM ({people}) p""",
        f"""INSERT INTO custom_model_budget(id, model, scope, user_id, nanos)
            SELECT gen_random_uuid(), 'glm-5', 'user', id, 10::bigint * {DOLLAR} FROM ({people}) p""",
    ):
        await db.execute(text(statement))
    found = await list_people(db, db, state="near", group="standard", search="n", page=2, page_size=2)
    assert (found["total"], [i["user_id"] for i in found["items"]]) == (40000, ["N00002", "N00003"])
    assert (await list_people(db, db, state="own", group="standard"))["total"] == 40000

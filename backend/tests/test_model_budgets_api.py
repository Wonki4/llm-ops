"""The monthly budgets of the signed-in user, with what was spent beside them."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text

from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.services.access_group_settings import save_order
from app.services.model_budgets import SpendRow, add_spend
from tests.conftest import KEY1, KEY2, KEY3, person, sign_in

ME = "/api/me/model-budgets"


@pytest.fixture(autouse=True)
def december(monkeypatch):
    clock = MagicMock(wraps=datetime)
    clock.now.return_value = datetime(2026, 12, 22, tzinfo=UTC)
    monkeypatch.setattr("app.api.model_budgets.datetime", clock)
    return clock


async def put(db, model="glm-5", scope="user", budget=20, **names):
    db.add(Budget(model=model, scope=scope, nanos=None if budget is None else budget * 10**9, **names))
    await db.commit()


def spent(key_hash, user_id, team_id, dollars, model="glm-5", days=0):
    at = int(datetime(2026, 12, 22, tzinfo=UTC).timestamp()) - days * 86400
    return SpendRow(at, key_hash, user_id, team_id, model, "d1", round(dollars * 10**9), 1, 0, 0, 0, 0)


def row(model, spent, budget, source="default"):
    return {"model": model, "spent": spent, "budget": budget, "source": source if budget is not None else None}


def seen(subject):
    return [{k: m[k] for k in ("model", "spent", "budget", "source")} for m in subject["models"]]


def by_scope(answer):
    return {(s["scope"], s["team_id"], s["user_id"], s["key_hash"]): s for s in answer["subjects"]}


# ─── Spend beside budgets ─────────────────────────────────────


async def test_a_user_sees_spend_beside_budgets(client, db):
    await put(db, model="*", budget=50)
    await put(db, model="glm-5", budget=20)
    used = [spent(KEY2, "HONG", "", 12), spent(KEY2, "HONG", "", 20.1, "qwen3-coder"), spent(KEY1, "HONG", "team-x", 7)]
    await add_spend(db, db, "one", [*used, spent(KEY2, "HONG", "", 99, days=30)])
    sign_in(person("HONG"), db)
    answer = (await client.get(ME)).json()
    december = {"period": "1mo", "start": "2026-12-01", "end": "2027-01-01"}
    assert [m["window"] for m in answer["subjects"][0]["models"]] == [december] * 3
    assert [s["scope"] for s in answer["subjects"]] == ["user"]
    assert seen(answer["subjects"][0]) == [
        row("*", 32.1, 50),
        row("glm-5", 12, 20),
        row("qwen3-coder", 20.1, None),
    ]


async def test_a_user_in_two_groups_has_the_budget_of_the_first(client, db):
    await put(db, budget=10)
    await put(db, scope="group", budget=50, team_id="developers")
    await put(db, scope="group", budget=80, team_id="researchers")
    await db.execute(
        text("""INSERT INTO "LiteLLM_UserTable"(user_id, models) VALUES ('HONG', '{developers,researchers}')""")
    )
    await add_spend(db, db, "one", [spent(KEY2, "HONG", "", 12)])
    sign_in(person("HONG"), db)

    async def shown():
        (mine,) = (await client.get(ME)).json()["subjects"]
        assert (mine["scope"], mine["team_id"], mine["user_id"]) == ("user", "", "HONG")
        return seen(mine)

    assert await shown() == [row("glm-5", 12, 50, "group")]
    await save_order(db, ["researchers", "developers"], "ADMIN")
    assert await shown() == [row("glm-5", 12, 80, "group")]
    await put(db, budget=200, user_id="HONG")
    assert await shown() == [row("glm-5", 12, 200, "exception")]


async def test_a_subject_without_a_budget_is_left_out(client, db):
    await add_spend(db, db, "one", [spent(KEY2, "HONG", "", 12)])
    sign_in(person("HONG"), db)
    assert (await client.get(ME)).json()["subjects"] == []


async def test_each_key_has_its_own_spend_and_budget(client, db):
    await put(db, scope="key", budget=5)
    await put(db, scope="key", key_hash=KEY2, budget=9)
    await put(db, scope="key", key_hash=KEY3, budget=1)
    await add_spend(db, db, "one", [spent(KEY1, "HONG", "team-x", 4), spent(KEY2, "HONG", "", 8)])
    sign_in(person("HONG"), db)
    found = by_scope((await client.get(ME)).json())
    assert {k: (s["key_alias"], seen(s)) for k, s in found.items()} == {
        ("key", "", "", KEY1): ("hong-1", [row("glm-5", 4, 5)]),
        ("key", "", "", KEY2): ("hong-2", [row("glm-5", 8, 9, "exception")]),
    }


async def test_a_member_sees_only_their_own_teams(client, db):
    await put(db, scope="team", budget=100)
    await put(db, scope="team_user", team_id="team-x", budget=30)
    await add_spend(db, db, "one", [spent(KEY1, "HONG", "team-x", 4), spent(KEY3, "KIM", "team-x", 8)])
    sign_in(person("HONG"), db)
    answer = (await client.get(ME, params={"team_id": "team-x"})).json()
    found = by_scope(answer)
    assert seen(found["team", "team-x", "", ""]) == [row("glm-5", 12, 100)]
    assert seen(found["team_user", "team-x", "HONG", ""]) == [row("glm-5", 4, 30, "team")]
    assert len(found) == 2 and {s["team_alias"] for s in answer["subjects"]} == {"X"}
    assert (await client.get(ME, params={"team_id": "team-z"})).status_code == 403


async def test_a_new_month_starts_at_nothing(client, db, december):
    await put(db, budget=20)
    await add_spend(db, db, "one", [spent(KEY2, "HONG", "", 12)])
    december.now.return_value = datetime(2026, 12, 31, 15, tzinfo=UTC)
    sign_in(person("HONG"), db)
    answer = (await client.get(ME)).json()
    january = {"period": "1mo", "start": "2027-01-01", "end": "2027-02-01"}
    assert [m["window"] for m in answer["subjects"][0]["models"]] == [january]
    assert seen(answer["subjects"][0]) == [row("glm-5", 0, 20)]

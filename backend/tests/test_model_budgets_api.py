"""Reading and changing monthly budgets, with what was spent beside them."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from app.db.models.custom_user import GlobalRole
from app.services.model_budgets import SpendRow, add_spend
from tests.conftest import KEY1, KEY2, KEY3, person, sign_in

ADMIN = "/api/admin/model-budgets"
ME = "/api/me/model-budgets"


@pytest.fixture(autouse=True)
def december(monkeypatch):
    clock = MagicMock(wraps=datetime)
    clock.now.return_value = datetime(2026, 12, 22, tzinfo=UTC)
    monkeypatch.setattr("app.api.model_budgets.datetime", clock)
    return clock


def body(**changes):
    return {"model": "glm-5", "scope": "user", "budget": 20} | changes


async def put(client, **changes):
    response = await client.put(ADMIN, json=body(**changes))
    assert response.status_code == 200, response.text
    return response.json()


def spent(key_hash, user_id, team_id, dollars, model="glm-5", month="2026-12"):
    return SpendRow(month, key_hash, user_id, team_id, model, "d1", round(dollars * 10**9), 1, 0, 0, 0, 0)


def row(model, spent, budget, source="default"):
    return {"model": model, "spent": spent, "budget": budget, "source": source if budget is not None else None}


def seen(subject):
    return [{k: m[k] for k in ("model", "spent", "budget", "source")} for m in subject["models"]]


def by_scope(answer):
    return {(s["scope"], s["team_id"], s["user_id"], s["key_hash"]): s for s in answer["subjects"]}


# ─── Who may do what ──────────────────────────────────────────


async def test_only_super_users_change_budgets(client):
    sign_in(person("HONG"))
    assert (await client.get(ADMIN, params={"model": "glm-5"})).status_code == 403
    assert (await client.get(f"{ADMIN}/applied", params={"user_id": "KIM"})).status_code == 403
    assert (await client.put(ADMIN, json=body())).status_code == 403
    assert (await client.delete(f"{ADMIN}/7e0f1a34-0000-4000-8000-000000000000")).status_code == 403


@pytest.mark.parametrize(
    "bad",
    [
        {"budget": -1},
        {"budget": 0.001},
        {"budget": 1_000_000_001},
        {"budget": "NaN"},
        {"model": "a,b"},
        {"model": " "},
        {"model": "a\x00b"},
        {"scope": "organization"},
        {"scope": "team", "user_id": "HONG"},
    ],
)
async def test_bad_budgets_are_refused(client, bad):
    sign_in(person("admin", GlobalRole.SUPER_USER))
    assert (await client.put(ADMIN, json=body(**bad))).status_code == 422


# ─── Rules ────────────────────────────────────────────────────


async def test_budgets_of_a_model_and_of_all_models(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    first = await put(client, budget=20)
    second = await put(client, budget=20.55)
    assert first["id"] == second["id"]
    await put(client, scope="key", key_hash=KEY1, budget=0)
    await put(client, scope="team", team_id="team-x", budget=None)
    await put(client, model=" * ", budget=1_000_000_000)
    found = (await client.get(ADMIN, params={"model": "glm-5"})).json()["budgets"]
    names = ("scope", "team_alias", "key_alias", "key_owner", "budget", "updated_by")
    assert [tuple(b[n] for n in names) for b in found] == [
        ("key", None, "hong-1", "HONG", 0, "admin"),
        ("team", "X", None, None, None, "admin"),
        ("user", None, None, None, 20.55, "admin"),
    ]
    found = (await client.get(ADMIN, params={"model": "*"})).json()["budgets"]
    assert [(b["model"], b["budget"]) for b in found] == [("*", 1_000_000_000)]


async def test_an_empty_default_is_no_budget_and_an_empty_exception_is_unlimited(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    await put(client, budget=20)
    assert await put(client, budget=None) is None
    kept = await put(client, user_id="HONG", budget=None)
    assert (kept["user_id"], kept["budget"]) == ("HONG", None)
    found = (await client.get(ADMIN, params={"model": "glm-5"})).json()["budgets"]
    assert [b["user_id"] for b in found] == ["HONG"]


async def test_deleting_an_exception(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    rule = await put(client, user_id="HONG")
    assert (await client.delete(f"{ADMIN}/{rule['id']}")).status_code == 200
    assert (await client.delete(f"{ADMIN}/{rule['id']}")).status_code == 404


# ─── Spend beside budgets ─────────────────────────────────────


async def test_a_user_sees_spend_beside_budgets(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    await put(client, model="*", budget=50)
    await put(client, model="glm-5", budget=20)
    used = [spent(KEY2, "HONG", "", 12), spent(KEY2, "HONG", "", 20.1, "qwen3-coder"), spent(KEY1, "HONG", "team-x", 7)]
    await add_spend(db, db, "one", [*used, spent(KEY2, "HONG", "", 99, month="2026-11")])
    sign_in(person("HONG"), db)
    answer = (await client.get(ME)).json()
    assert (answer["month"], answer["starts_again"]) == ("2026-12", "2027-01-01")
    assert [s["scope"] for s in answer["subjects"]] == ["user"]
    assert seen(answer["subjects"][0]) == [
        row("*", 32.1, 50),
        row("glm-5", 12, 20),
        row("qwen3-coder", 20.1, None),
    ]


async def test_a_subject_without_a_budget_is_left_out(client, db):
    await add_spend(db, db, "one", [spent(KEY2, "HONG", "", 12)])
    sign_in(person("HONG"), db)
    assert (await client.get(ME)).json()["subjects"] == []


async def test_each_key_has_its_own_spend_and_budget(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    await put(client, scope="key", budget=5)
    await put(client, scope="key", key_hash=KEY2, budget=9)
    await put(client, scope="key", key_hash=KEY3, budget=1)
    await add_spend(db, db, "one", [spent(KEY1, "HONG", "team-x", 4), spent(KEY2, "HONG", "", 8)])
    sign_in(person("HONG"), db)
    found = by_scope((await client.get(ME)).json())
    assert {k: (s["key_alias"], seen(s)) for k, s in found.items()} == {
        ("key", "", "", KEY1): ("hong-1", [row("glm-5", 4, 5)]),
        ("key", "", "", KEY2): ("hong-2", [row("glm-5", 8, 9, "exception")]),
    }


async def test_a_member_sees_only_their_own_teams(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    await put(client, scope="team", budget=100)
    await put(client, scope="team_user", team_id="team-x", budget=30)
    await add_spend(db, db, "one", [spent(KEY1, "HONG", "team-x", 4), spent(KEY3, "KIM", "team-x", 8)])
    sign_in(person("HONG"), db)
    answer = (await client.get(ME, params={"team_id": "team-x"})).json()
    found = by_scope(answer)
    assert seen(found["team", "team-x", "", ""]) == [row("glm-5", 12, 100)]
    assert seen(found["team_user", "team-x", "HONG", ""]) == [row("glm-5", 4, 30, "team")]
    assert len(found) == 2 and {s["team_alias"] for s in answer["subjects"]} == {"X"}
    assert (await client.get(ME, params={"team_id": "team-z"})).status_code == 403


async def test_a_team_page_lists_the_members_with_their_own_budget(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    await put(client, scope="team", team_id="team-x", budget=100)
    await put(client, scope="team_user", budget=30)
    await put(client, scope="team_user", team_id="team-x", user_id="KIM", budget=50)
    await put(client, scope="team_user", team_id="team-y", user_id="LEE", budget=1)
    await add_spend(db, db, "one", [spent(KEY1, "HONG", "team-x", 4), spent(KEY3, "KIM", "team-x", 8)])
    found = by_scope((await client.get(f"{ADMIN}/applied", params={"team_id": "team-x"})).json())
    assert {k: seen(s) for k, s in found.items()} == {
        ("team", "team-x", "", ""): [row("glm-5", 12, 100, "exception")],
        ("team_user", "team-x", "", ""): [row("glm-5", None, 30)],
        ("team_user", "team-x", "KIM", ""): [row("glm-5", 8, 50, "exception")],
    }


async def test_a_member_with_one_exception_keeps_the_other_budgets(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    await put(client, model="*", scope="team_user", budget=200)
    await put(client, scope="team_user", team_id="team-x", user_id="KIM", budget=50)
    found = by_scope((await client.get(f"{ADMIN}/applied", params={"team_id": "team-x"})).json())
    assert seen(found["team_user", "team-x", "KIM", ""]) == [row("*", 0, 200), row("glm-5", 0, 50, "exception")]


async def test_an_admin_sees_all_kinds_of_one_user(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    for scope in ("user", "team_user", "key", "team"):
        await put(client, scope=scope)
    found = by_scope((await client.get(f"{ADMIN}/applied", params={"user_id": "HONG"})).json())
    assert set(found) == {
        ("user", "", "HONG", ""),
        ("team_user", "team-x", "HONG", ""),
        ("team", "team-x", "", ""),
        ("team_user", "team-y", "HONG", ""),
        ("team", "team-y", "", ""),
        ("key", "", "", KEY1),
        ("key", "", "", KEY2),
    }


async def test_applied_needs_exactly_one_subject(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    for asked in ({}, {"user_id": "HONG", "team_id": "team-x"}):
        assert (await client.get(f"{ADMIN}/applied", params=asked)).status_code == 422


async def test_removing_and_setting_a_budget_again_keeps_the_spend(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    await put(client, budget=20)
    await add_spend(db, db, "one", [spent(KEY2, "HONG", "", 12)])
    await put(client, budget=None)
    await put(client, budget=15)
    sign_in(person("HONG"), db)
    assert seen((await client.get(ME)).json()["subjects"][0]) == [row("glm-5", 12, 15)]


async def test_a_new_month_starts_at_nothing(client, db, december):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    await put(client, budget=20)
    await add_spend(db, db, "one", [spent(KEY2, "HONG", "", 12)])
    december.now.return_value = datetime(2026, 12, 31, 15, tzinfo=UTC)
    sign_in(person("HONG"), db)
    answer = (await client.get(ME)).json()
    assert (answer["month"], answer["starts_again"]) == ("2027-01", "2027-02-01")
    assert seen(answer["subjects"][0]) == [row("glm-5", 0, 20)]

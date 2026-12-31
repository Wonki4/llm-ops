"""What each team of the signed-in user spent, and the user in it, beside the budgets that hold them."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, text

from app.db.models.custom_member_budget_boost import CustomMemberBudgetBoost
from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_user import GlobalRole
from app.services import model_budgets, team_budgets
from app.services.model_budgets import SpendRow, add_spend
from tests.conftest import KEY1, KEY2, KEY3, person, sign_in

URL = "/api/teams/budgets"
AT = datetime(2026, 12, 22, 3, tzinfo=UTC)  # a Tuesday
MONTH = {"period": "1mo", "start": "2026-12-01", "end": "2027-01-01"}
WEEK = {"period": "7d", "start": "2026-12-21", "end": "2026-12-28"}


@pytest.fixture(autouse=True)
def now(monkeypatch):
    monkeypatch.setattr(model_budgets, "_now", lambda: AT)
    monkeypatch.setattr(team_budgets, "_now", lambda: AT)
    monkeypatch.setattr(team_budgets, "_added_up", {})


@pytest.fixture
async def hong(db):
    """HONG is in the teams X and Y, and signed in."""
    await db.execute(text("""INSERT INTO "LiteLLM_UserTable"(user_id, teams) VALUES ('HONG', '{team-x,team-y}')"""))
    sign_in(person("HONG"), db)
    return db


async def give(db, budget, scope="team", model="*", period="1mo", **names):
    db.add(Budget(model=model, scope=scope, period=period, nanos=None if budget is None else budget * 10**9, **names))
    await db.commit()


async def spend(db, batch, *rows):
    at = int(AT.timestamp())
    counted = [(at, key, who, team, "glm-5", "d1", round(usd * 10**9), 1, 0, 0, 0, 0) for key, who, team, usd in rows]
    await add_spend(db, db, batch, [SpendRow(*one) for one in counted])


async def litellm_team(db, team_id, **values):
    names = ", ".join(f"{name} = :{name}" for name in values)
    await db.execute(text(f'UPDATE "LiteLLM_TeamTable" SET {names} WHERE team_id = :id'), {"id": team_id, **values})


async def litellm_member(db, team_id, spent, budget_id=None):
    where = "user_id = 'HONG' AND team_id = :team"
    change = text(f'UPDATE "LiteLLM_TeamMembership" SET spend = :spent, budget_id = :budget WHERE {where}')
    await db.execute(change, {"spent": spent, "budget": budget_id, "team": team_id})


async def litellm_budget(db, budget_id, amount, duration="30d"):
    await db.execute(
        text('INSERT INTO "LiteLLM_BudgetTable"(budget_id, max_budget, budget_duration) VALUES (:id, :amount, :every)'),
        {"id": budget_id, "amount": amount, "every": duration},
    )


async def seen(client):
    answer = await client.get(URL)
    assert answer.status_code == 200, answer.text
    return {one["team_id"]: one for one in answer.json()["teams"]}


def row(spent, budget=None, period=None, window=None):
    return {"spent": spent, "budget": budget, "period": period, "window": window}


# ─── Which budget ─────────────────────────────────────────────


async def test_the_budgets_of_the_gateway_with_the_spend_of_their_own_periods(client, hong):
    await give(hong, 1000)  # for every team. LiteLLM does not know it.
    await give(hong, 50, scope="team_user", team_id="team-x", period="7d")
    await spend(hong, "one", (KEY1, "HONG", "team-x", 12.45), (KEY3, "KIM", "team-x", 400), (KEY2, "HONG", "", 99))
    found = await seen(client)
    assert found["team-x"]["team"] == row(412.45, 1000, "1mo", MONTH)  # without the personal key
    assert found["team-x"]["me"] == row(12.45, 50, "7d", WEEK)
    assert found["team-y"]["team"] == row(0, 1000, "1mo", MONTH)


async def test_the_budgets_of_litellm_where_the_gateway_has_none(client, hong):
    await litellm_team(hong, "team-x", max_budget=500, spend=463.1, budget_duration="30d")
    await litellm_budget(hong, "own", 20, "7d")
    await litellm_member(hong, "team-x", 20, "own")
    found = await seen(client)
    assert found["team-x"]["team"] == row(463.1, 500, "1mo", MONTH)
    assert found["team-x"]["me"] == row(20, 20, "7d", WEEK)


async def test_without_a_budget_it_is_what_litellm_counted_until_now(client, hong):
    await litellm_team(hong, "team-x", spend=62.1)
    await litellm_member(hong, "team-x", 4.8)
    found = await seen(client)
    assert (found["team-x"]["team"], found["team-x"]["me"]) == (row(62.1), row(4.8))
    assert (found["team-y"]["team"], found["team-y"]["me"]) == (row(0), row(0))


async def test_a_budget_for_a_single_model_is_not_the_teams(client, hong):
    await give(hong, 10, model="glm-5", team_id="team-x")
    await litellm_team(hong, "team-x", spend=62.1)
    assert (await seen(client))["team-x"]["team"] == row(62.1)


async def test_a_member_without_an_own_budget_has_the_one_of_each_member(client, hong):
    await litellm_team(hong, "team-x", metadata='{"team_member_budget_id": "each"}')
    await litellm_budget(hong, "each", 30)
    await litellm_member(hong, "team-x", 4.8, "each")
    assert (await seen(client))["team-x"]["me"] == row(4.8, 30, "1mo", MONTH)


async def test_a_member_told_no_limit_has_none(client, hong):
    await litellm_team(hong, "team-x", metadata='{"team_member_budget_id": "each"}')
    await litellm_budget(hong, "each", 30)
    await litellm_budget(hong, "own", 10**9, None)
    await litellm_member(hong, "team-x", 4.8, "own")
    assert (await seen(client))["team-x"]["me"] == row(4.8)


async def test_of_two_budgets_the_fuller_one_is_shown(client, hong):
    await give(hong, 1000)
    await spend(hong, "one", (KEY1, "HONG", "team-x", 100), (KEY1, "HONG", "team-y", 100))
    await litellm_team(hong, "team-x", max_budget=500, spend=490, budget_duration="7d")
    await litellm_team(hong, "team-y", max_budget=5000, spend=100, budget_duration="7d")
    found = await seen(client)
    assert found["team-x"]["team"] == row(490, 500, "7d", WEEK)
    assert found["team-y"]["team"] == row(100, 1000, "1mo", MONTH)


async def test_a_budget_saved_in_both_has_the_gateways_count_until_litellm_blocks(client, hong):
    await give(hong, 500, team_id="team-x")
    await give(hong, 500, team_id="team-y")
    await spend(hong, "one", (KEY1, "HONG", "team-x", 100), (KEY1, "HONG", "team-y", 100))
    await litellm_team(hong, "team-x", max_budget=500, spend=101, budget_duration="1mo")
    await litellm_team(hong, "team-y", max_budget=500, spend=500, budget_duration="1mo")
    found = await seen(client)
    assert found["team-x"]["team"] == row(100, 500, "1mo", MONTH)
    assert found["team-y"]["team"] == row(500, 500, "1mo", MONTH)


async def test_a_budget_of_nothing_comes_first(client, hong):
    await give(hong, 0, team_id="team-x")
    await litellm_team(hong, "team-x", max_budget=500, spend=490, budget_duration="7d")
    assert (await seen(client))["team-x"]["team"] == row(0, 0, "1mo", MONTH)


async def test_a_raised_member_has_the_raised_amount(client, hong):
    await give(hong, 50, scope="team_user", team_id="team-x")
    for who, amount, days in (("HONG", 80, 3), ("KIM", 900, 3)):
        hong.add(CustomMemberBudgetBoost(
            team_id="team-x", user_id=who, original_max_budget=50, boost_max_budget=amount,
            expires_at=datetime.now(UTC) + timedelta(days=days), status="active",
        ))
    await hong.commit()
    assert (await seen(client))["team-x"]["me"] == row(0, 80, "1mo", MONTH)


# ─── Whose ────────────────────────────────────────────────────


async def test_my_keys_are_counted_per_team(client, hong):
    another = """INSERT INTO "LiteLLM_VerificationToken"(token, user_id, team_id) VALUES ('k', 'HONG', 'team-x')"""
    await hong.execute(text(another))
    found = await seen(client)
    assert {team: one["my_keys"] for team, one in found.items()} == {"team-x": 2, "team-y": 0}


async def test_only_teams_that_the_list_shows(client, hong):
    await hong.execute(text("""INSERT INTO custom_portal_settings(key, value) VALUES
        ('hidden_teams', '["team-x"]'), ('hidden_teams_strict', '["team-y"]')"""))
    assert set(await seen(client)) == {"team-x"}
    sign_in(person("HONG", GlobalRole.SUPER_USER), hong)
    assert set(await seen(client)) == {"team-x", "team-y"}


async def test_somebody_without_a_team_gets_an_empty_list(client, db):
    sign_in(person("NOBODY"), db)
    assert await seen(client) == {}


# ─── How much is read ─────────────────────────────────────────


async def test_more_teams_do_not_ask_more_questions(client, hong):
    await give(hong, 1000)
    await give(hong, 50, scope="team_user")
    asked = []

    def note(_conn, _cursor, statement, *_):
        if statement.strip().startswith("SELECT"):
            asked.append(statement)

    event.listen(hong.bind.sync_connection, "before_cursor_execute", note)
    await seen(client)
    of_two = len(asked)
    for change in (
        """INSERT INTO "LiteLLM_TeamTable"(team_id, team_alias) SELECT 't'||i, 'T'||i FROM generate_series(1, 20) i""",
        """UPDATE "LiteLLM_UserTable" SET teams = teams || ARRAY(SELECT 't'||i FROM generate_series(1, 20) i)""",
    ):
        await hong.execute(text(change))
    asked.clear()
    assert len(await seen(client)) == 22
    assert len(asked) == of_two > 0


async def test_a_team_is_added_up_once_for_all_who_look(client, hong, monkeypatch):
    await give(hong, 1000)
    await give(hong, 50, scope="team_user")
    await spend(hong, "one", (KEY1, "HONG", "team-x", 10))
    assert (await seen(client))["team-x"]["team"]["spent"] == 10
    await spend(hong, "two", (KEY1, "HONG", "team-x", 5))
    found = await seen(client)
    assert (found["team-x"]["team"]["spent"], found["team-x"]["me"]["spent"]) == (10, 15)  # one's own is always read
    later = team_budgets.monotonic() + team_budgets.KEPT_SECONDS
    monkeypatch.setattr(team_budgets, "monotonic", lambda: later)
    assert (await seen(client))["team-x"]["team"]["spent"] == 15

"""The table of one subject: what it shows, and what saving it changes here and in LiteLLM."""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select, text

from app.db.models.custom_member_budget_boost import CustomMemberBudgetBoost
from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_model_rate_limit import CustomModelRateLimit as RateLimit
from app.services import model_rate_limits
from app.services.budget_periods import window
from app.services.litellm_totals import members_totals
from app.services.model_budgets import DOLLAR, SpendRow, Subject, add_spend
from app.services.subject_limits import Change, follow_litellm, follow_rate, read_table, save_rows
from tests.conftest import KEY1, KEY2
from tests.test_litellm_totals import common, like_litellm, own, row_of

TEAM = Subject("team", "team-x")
EACH = Subject("team_user", "team-x")
HONG = Subject("team_user", "team-x", "HONG")
PERSON = Subject("user", user_id="HONG")
KEY = Subject("key", key_hash=KEY1)
PERSONAL_KEY = Subject("key", key_hash=KEY2)


def served(name, price=1e-6, groups=()):
    info = {"id": f"id-{name}", "access_groups": list(groups)}
    return {"model_name": name, "litellm_params": {"model": name, "input_cost_per_token": price}, "model_info": info}


@pytest.fixture
def litellm(monkeypatch):
    monkeypatch.setattr(model_rate_limits, "_served", None)
    monkeypatch.setattr(model_rate_limits, "_read_again_at", float("-inf"))
    client = AsyncMock()
    client.get_model_info.return_value = [served("glm-5", groups=["vip"]), served("qwen"), served("free", price=0)]
    return client


async def models_of(db, table, key, value, models):
    await db.execute(text(f'UPDATE "{table}" SET models = :m WHERE {key} = :v'), {"m": models, "v": value})


async def budget(db, subject, model="*", dollars=None, period="1mo", since=None, outside=False):
    nanos = None if dollars is None else round(dollars * DOLLAR)
    db.add(Budget(model=model, **subject._asdict(), nanos=nanos, period=period, since=since, outside_total=outside))
    await db.commit()


async def limit(db, subject, model="glm-5", tpm=None, rpm=None):
    db.add(RateLimit(model=model, **subject._asdict(), tpm=tpm, rpm=rpm))
    await db.commit()


async def spend(db, key, user, team, dollars, model="glm-5", days_ago=0):
    at, nanos = int(datetime.now(UTC).timestamp()) - days_ago * 86400, round(dollars * DOLLAR)
    row = SpendRow(at, key, user, team, model, "d", nanos, 1, 0, 0, 0, 0)
    await add_spend(db, db, uuid.uuid4().hex, [row])


async def raise_for_a_time(db, dollars, status="active", days=3):
    db.add(
        CustomMemberBudgetBoost(
            team_id="team-x",
            user_id="HONG",
            original_max_budget=50,
            boost_max_budget=dollars,
            expires_at=datetime.now(UTC) + timedelta(days=days),
            status=status,
        )
    )
    await db.commit()


async def table(db, litellm, subject):
    return await read_table(db, db, litellm, subject, editable=True)


async def rows(db, litellm, subject):
    return {r["model"]: r for r in (await table(db, litellm, subject))["rows"]}


async def usable(db, litellm, subject):
    return [model for model, row in (await rows(db, litellm, subject)).items() if row["usable"]]


async def save(db, litellm, subject, *changes):
    await save_rows(db, db, litellm, subject, [Change(**c) for c in changes], by="ADMIN")


async def budgets(db):
    found = await db.execute(select(Budget.scope, Budget.team_id, Budget.user_id, Budget.model, Budget.nanos))
    return {(r.scope, r.team_id, r.user_id, r.model): r.nanos and r.nanos / DOLLAR for r in found}


async def limits(db):
    found = await db.execute(
        select(RateLimit.scope, RateLimit.team_id, RateLimit.user_id, RateLimit.model, RateLimit.tpm, RateLimit.rpm)
    )
    return {tuple(r)[:4]: (r.tpm, r.rpm) for r in found}


# ─── Which rows ───────────────────────────────────────────────


async def test_the_models_a_team_can_use(db, litellm):
    assert await usable(db, litellm, TEAM) == ["*", "free", "glm-5", "qwen"]  # no list means all
    await models_of(db, "LiteLLM_TeamTable", "team_id", "team-x", ["qwen", "gone"])
    assert await usable(db, litellm, TEAM) == ["*", "qwen"]
    assert await usable(db, litellm, HONG) == ["*", "qwen"]
    await models_of(db, "LiteLLM_TeamTable", "team_id", "team-x", ["vip"])
    assert await usable(db, litellm, EACH) == ["*", "glm-5"]
    await models_of(db, "LiteLLM_TeamTable", "team_id", "team-x", ["no-default-models"])
    assert await usable(db, litellm, TEAM) == ["*"]
    await db.execute(text("""INSERT INTO "LiteLLM_AccessGroupTable" VALUES ('g', 'G', '{free}')"""))
    await db.execute(text("""UPDATE "LiteLLM_TeamTable" SET access_group_ids = '{g}'"""))
    assert await usable(db, litellm, TEAM) == ["*", "free"]


async def test_the_models_a_person_and_a_key_can_use(db, litellm):
    assert await usable(db, litellm, PERSON) == ["*"]  # nobody without a grant has personal access
    await db.execute(text("""INSERT INTO "LiteLLM_UserTable"(user_id, models) VALUES ('HONG', '{vip,qwen}')"""))
    assert await usable(db, litellm, PERSON) == ["*", "glm-5", "qwen"]
    assert await usable(db, litellm, PERSONAL_KEY) == ["*", "glm-5", "qwen"]
    await models_of(db, "LiteLLM_TeamTable", "team_id", "team-x", ["free"])
    assert await usable(db, litellm, KEY) == ["*", "free"]
    await models_of(db, "LiteLLM_VerificationToken", "token", KEY1, ["all-team-models"])
    assert await usable(db, litellm, KEY) == ["*", "free"]
    await models_of(db, "LiteLLM_VerificationToken", "token", KEY1, ["qwen"])
    assert await usable(db, litellm, KEY) == ["*", "qwen"]


async def test_models_that_still_have_a_value_or_spend_come_last(db, litellm):
    await models_of(db, "LiteLLM_TeamTable", "team_id", "team-x", ["qwen"])
    await budget(db, TEAM, "old", 5)
    await budget(db, Subject("team"), "elsewhere", 5)
    await spend(db, KEY1, "HONG", "team-x", 2, model="glm-5")
    found = await rows(db, litellm, TEAM)
    # org/A has a limit of LiteLLM itself.
    assert [(m, r["usable"]) for m, r in found.items()] == [
        ("*", True),
        ("qwen", True),
        ("glm-5", False),
        ("old", False),
        ("org/A", False),
    ]
    assert found["org/A"]["litellm"] == {"tpm": None, "rpm": 700}


async def test_a_model_without_a_price_is_told(db, litellm):
    found = await rows(db, litellm, TEAM)
    assert (found["glm-5"]["priced"], found["free"]["priced"]) == (True, False)


async def test_without_an_answer_of_litellm_there_is_no_table(db, litellm):
    litellm.get_model_info.side_effect = httpx.ConnectError("down")
    with pytest.raises(HTTPException) as refused:
        await table(db, litellm, TEAM)
    assert refused.value.status_code == 502


async def test_what_litellm_does_not_know(db, litellm):
    assert await table(db, litellm, Subject("team", "nowhere")) is None
    with pytest.raises(HTTPException) as refused:
        await save(db, litellm, Subject("team_user", "team-x", "PARK"), {"model": "*", "budget": 5})
    assert refused.value.status_code == 404
    assert await budgets(db) == {}


# ─── What a row says ──────────────────────────────────────────


async def test_a_row_says_what_applies_without_the_own_value(db, litellm):
    await budget(db, Subject("team_user"), "glm-5", 10)
    await limit(db, Subject("team_user"), "glm-5", tpm=100, rpm=1)
    row = (await rows(db, litellm, HONG))["glm-5"]
    assert (row["budget"], row["own_budget"], row["other_budget"]) == (10, False, 10)
    assert (row["tpm"], row["rpm"], row["own_rate"], row["other_tpm"], row["other_rpm"]) == (100, 1, False, 100, 1)
    await budget(db, EACH, "glm-5", 20)
    await budget(db, HONG, "glm-5", None)
    await limit(db, HONG, "glm-5", tpm=None, rpm=7)
    row = (await rows(db, litellm, HONG))["glm-5"]
    assert (row["budget"], row["own_budget"], row["other_budget"]) == (None, True, 20)
    assert (row["tpm"], row["rpm"], row["own_rate"], row["other_tpm"], row["other_rpm"]) == (None, 7, True, 100, 1)
    row = (await rows(db, litellm, EACH))["glm-5"]
    assert (row["budget"], row["own_budget"], row["other_budget"], row["spent"]) == (20, True, 10, None)


async def test_a_row_of_a_person_says_which_group_it_comes_from(db, litellm):
    """Budget, TPM and RPM are picked apart, each from the group with the most."""
    await db.execute(
        text("""INSERT INTO "LiteLLM_UserTable"(user_id, models) VALUES ('HONG', '{vip,developers,researchers}')""")
    )
    await budget(db, Subject("user"), "glm-5", 10)
    await limit(db, Subject("user"), "glm-5", tpm=100, rpm=1)

    async def shown():
        row = (await rows(db, litellm, PERSON))["glm-5"]
        fields = ("budget", "own_budget", "other_budget", "budget_from", "tpm", "own_rate", "other_tpm", "tpm_from")
        return tuple(row[field] for field in fields)

    assert await shown() == (10, False, 10, None, 100, False, 100, None)
    await budget(db, Subject("group", "developers"), "glm-5", 50)
    assert await shown() == (50, False, 50, "developers", 100, False, 100, None)
    await budget(db, Subject("group", "researchers"), "glm-5", 80)
    await limit(db, Subject("group", "developers"), "glm-5", tpm=500, rpm=5)
    assert await shown() == (80, False, 80, "researchers", 500, False, 500, "developers")
    await budget(db, Subject("group", "vip"), "glm-5", 60)
    await limit(db, Subject("group", "vip"), "glm-5", tpm=200, rpm=50)
    assert await shown() == (80, False, 80, "researchers", 500, False, 500, "developers")
    row = (await rows(db, litellm, PERSON))["glm-5"]
    assert (row["rpm"], row["other_rpm"], row["rpm_from"]) == (50, 50, "vip")
    await budget(db, PERSON, "glm-5", 200)
    assert await shown() == (200, True, 80, None, 500, False, 500, "developers")
    await limit(db, PERSON, "glm-5", tpm=7)
    row = (await rows(db, litellm, PERSON))["glm-5"]
    assert (row["tpm"], row["rpm"], row["tpm_from"], row["rpm_from"]) == (7, None, None, None)


async def test_a_group_reaches_no_team_and_no_other_person(db, litellm):
    await db.execute(text("""INSERT INTO "LiteLLM_UserTable"(user_id, models) VALUES ('HONG', '{vip}')"""))
    await budget(db, Subject("group", "team-x"), "glm-5", 50)
    for subject in (TEAM, EACH, HONG, KEY, PERSON):
        row = (await rows(db, litellm, subject))["glm-5"]
        assert (row["budget"], row["budget_from"]) == (None, None), subject


async def test_spend_of_this_month(db, litellm):
    await spend(db, KEY1, "HONG", "team-x", 2.5)
    await spend(db, KEY1, "HONG", "team-x", 1, model="qwen")
    found = await rows(db, litellm, HONG)
    assert (found["*"]["spent"], found["glm-5"]["spent"], found["free"]["spent"]) == (3.5, 2.5, 0)
    assert (await rows(db, litellm, Subject("team")))["*"]["spent"] is None
    answer = await table(db, litellm, HONG)
    assert answer["name"] == "HONG"
    month = window("1mo", None, datetime.now(UTC)).shown()
    assert [(r["period"], r["window"]) for r in answer["rows"]] == [(None, month)] * 4


async def test_the_total_is_litellms_until_a_new_one_applies(db, litellm):
    await db.execute(
        text(
            """UPDATE "LiteLLM_TeamTable" SET max_budget = 1000, spend = 640, budget_duration = '30d'
               WHERE team_id = 'team-x'"""
        )
    )
    row = (await rows(db, litellm, TEAM))["*"]
    assert (row["budget"], row["own_budget"], row["other_budget"]) == (1000, True, None)
    del row["litellm"]["restarts"]
    no_rate = {"tpm": None, "rpm": None}
    assert row["litellm"] == {"budget": 1000, "spent": 640, "period": "1mo", "state": "only", "own": True} | no_rate
    await budget(db, TEAM, "*", 1000)
    assert (await rows(db, litellm, TEAM))["*"]["litellm"]["state"] == "same"
    await db.execute(text("""UPDATE "LiteLLM_TeamTable" SET spend = 1000"""))
    assert (await rows(db, litellm, TEAM))["*"]["litellm"]["state"] == "differs"  # LiteLLM blocks already
    await db.execute(text("""UPDATE "LiteLLM_TeamTable" SET spend = 0, max_budget = 5"""))
    row = (await rows(db, litellm, TEAM))["*"]
    assert (row["budget"], row["litellm"]["state"]) == (1000, "differs")
    await db.execute(text("""UPDATE "LiteLLM_TeamTable" SET max_budget = NULL"""))
    row = (await rows(db, litellm, TEAM))["*"]
    nothing = {"budget": None, "spent": 0, "period": "1mo", "state": "none", "own": False}
    assert row["litellm"] == nothing | no_rate | {"restarts": []}


async def test_the_total_of_a_member(db, litellm):
    await common(db, budget=50, tpm=1000, rpm=10)
    row = (await rows(db, litellm, HONG))["*"]
    assert (row["budget"], row["own_budget"], row["other_budget"]) == (50, False, 50)
    assert (row["tpm"], row["rpm"], row["own_rate"], row["other_tpm"]) == (1000, 10, False, 1000)
    await own(db, budget=80, tpm=5)
    row = (await rows(db, litellm, HONG))["*"]
    assert (row["budget"], row["own_budget"], row["other_budget"]) == (80, True, 50)
    assert (row["tpm"], row["rpm"], row["own_rate"], row["other_tpm"]) == (5, None, True, 1000)


async def test_a_persons_old_budget_is_never_the_new_one(db, litellm):
    await db.execute(
        text("""INSERT INTO "LiteLLM_UserTable"(user_id, max_budget, spend, tpm_limit) VALUES ('HONG', 100, 40, 9)""")
    )
    row = (await rows(db, litellm, PERSON))["*"]
    assert (row["budget"], row["own_budget"], row["tpm"], row["own_rate"]) == (None, False, 9, True)
    old = {"budget": 100, "spent": 40, "period": None, "state": "differs", "own": True, "tpm": 9, "rpm": None}
    assert row["litellm"] == old | {"restarts": []}


async def test_a_total_rate_is_litellms_until_a_new_one_applies(db, litellm):
    like_litellm(litellm, db)
    await db.execute(text("""UPDATE "LiteLLM_TeamTable" SET tpm_limit = 500, rpm_limit = 5 WHERE team_id = 'team-x'"""))

    async def shown():
        row = (await rows(db, litellm, TEAM))["*"]
        old = row["litellm"]
        return (row["tpm"], row["rpm"], row["own_rate"], row["other_tpm"]), (old["tpm"], old["rpm"], old["own"])

    assert await shown() == ((500, 5, True, None), (500, 5, True))
    await limit(db, Subject("team"), "*", tpm=100)
    assert await shown() == ((100, None, False, 100), (500, 5, True)), "both hold the team, so both are shown"
    await save(db, litellm, TEAM, {"model": "*", "tpm": 900, "rpm": None})
    assert await shown() == ((900, None, True, 100), (900, None, True))
    await db.execute(text("""UPDATE "LiteLLM_TeamTable" SET tpm_limit = 7"""))
    assert await shown() == ((900, None, True, 100), (7, None, True))
    await save(db, litellm, TEAM, {"model": "*", "reset": True})
    assert await shown() == ((100, None, False, 100), (None, None, False))


async def test_the_total_rate_of_a_member_comes_from_the_closest_rule(db, litellm):
    await common(db, budget=None, tpm=1000, rpm=10)
    await limit(db, EACH, "*", tpm=2000)

    async def shown():
        row = (await rows(db, litellm, HONG))["*"]
        old = row["litellm"]
        return (row["tpm"], row["rpm"], row["own_rate"], row["other_tpm"]), (old["tpm"], old["rpm"], old["own"])

    assert await shown() == ((2000, None, False, 2000), (1000, 10, False))
    await own(db, budget=80, tpm=1000, rpm=10)
    assert (await shown())[1] == (1000, 10, True), "the budget is their own, the rate a copy"
    await limit(db, HONG, "*", rpm=7)
    assert (await shown())[0] == (None, 7, True, 2000)


# ─── Saving ───────────────────────────────────────────────────


async def test_only_what_is_sent_changes(db, litellm):
    await budget(db, TEAM, "qwen", 3)
    await limit(db, TEAM, "glm-5", tpm=1, rpm=1)
    await save(db, litellm, TEAM, {"model": "glm-5", "budget": "12.50"}, {"model": "free", "tpm": None, "rpm": 5})
    assert await budgets(db) == {("team", "team-x", "", "qwen"): 3, ("team", "team-x", "", "glm-5"): 12.5}
    assert await limits(db) == {("team", "team-x", "", "glm-5"): (1, 1), ("team", "team-x", "", "free"): (None, 5)}
    assert not litellm.update_team.called
    await save(db, litellm, TEAM, {"model": "glm-5", "budget": 1})
    assert (await budgets(db))["team", "team-x", "", "glm-5"] == 1
    assert (await db.scalar(select(Budget.updated_by).where(Budget.model == "glm-5"))) == "ADMIN"


async def test_no_limit_is_kept_only_where_something_else_would_apply(db, litellm):
    await budget(db, HONG, "glm-5", 3)
    await limit(db, HONG, "glm-5", tpm=1)
    nothing = {"model": "glm-5", "budget": None, "tpm": None, "rpm": None}
    await save(db, litellm, HONG, nothing)
    assert (await budgets(db), await limits(db)) == ({}, {})
    await budget(db, EACH, "glm-5", 3)
    await limit(db, EACH, "glm-5", tpm=1)
    await save(db, litellm, HONG, nothing)
    assert (await budgets(db))["team_user", "team-x", "HONG", "glm-5"] is None
    assert (await limits(db))["team_user", "team-x", "HONG", "glm-5"] == (None, None)


async def test_back_to_what_applies_without_the_own_value(db, litellm):
    await budget(db, HONG, "glm-5", 3)
    await limit(db, HONG, "glm-5", tpm=1)
    await budget(db, EACH, "glm-5", 9)
    await save(db, litellm, HONG, {"model": "glm-5", "reset": True})
    assert (await budgets(db), await limits(db)) == ({("team_user", "team-x", "", "glm-5"): 9}, {})
    assert not litellm.patch_team_member.called


async def test_a_budget_only_litellm_has_for_a_member_can_be_given_up(db, litellm):
    await common(db, budget=50)
    await budget(db, EACH, "*", 50)
    await own(db, budget=80)
    like_litellm(litellm, db)
    row = (await rows(db, litellm, HONG))["*"]
    assert (row["budget"], row["own_budget"]) == (50, False)
    assert (row["litellm"]["state"], row["litellm"]["own"]) == ("differs", True)
    await save(db, litellm, HONG, {"model": "*", "reset": True})
    row = (await rows(db, litellm, HONG))["*"]
    assert (await row_of(db), row["litellm"]["state"], row["litellm"]["own"]) == ("common", "same", False)


async def test_a_total_is_saved_in_both(db, litellm):
    await save(db, litellm, TEAM, {"model": "*", "budget": 500, "tpm": 1000, "rpm": None})
    assert await budgets(db) == {("team", "team-x", "", "*"): 500}
    assert await limits(db) == {("team", "team-x", "", "*"): (1000, None)}
    litellm.update_team.assert_awaited_once_with(
        "team-x", max_budget=500.0, budget_duration="1mo", tpm_limit=1000, rpm_limit=None
    )


@pytest.mark.parametrize("subject", [TEAM, EACH, HONG, KEY, PERSON])
async def test_a_total_rate_is_saved_in_both(db, litellm, subject):
    await common(db, budget=50, tpm=None, rpm=None)
    like_litellm(litellm, db)

    async def shown():
        row = (await rows(db, litellm, subject))["*"]
        return (row["tpm"], row["rpm"], row["own_rate"]), (row["litellm"]["tpm"], row["litellm"]["rpm"])

    await save(db, litellm, subject, {"model": "*", "tpm": 1000, "rpm": None})
    assert await limits(db) == {(*subject[:3], "*"): (1000, None)}
    assert await shown() == ((1000, None, True), (1000, None))
    assert await budgets(db) == {}
    await save(db, litellm, subject, {"model": "*", "tpm": None, "rpm": None})
    assert await limits(db) == {}
    assert await shown() == ((None, None, False), (None, None))


@pytest.mark.parametrize("subject", [*map(Subject, ("user", "team", "team_user", "key")), Subject("group", "vip")])
async def test_a_total_for_many_subjects_is_only_here(db, litellm, subject):
    await save(db, litellm, subject, {"model": "*", "budget": 5, "tpm": 1000, "rpm": None})
    row = (await rows(db, litellm, subject))["*"]
    assert (row["budget"], row["tpm"], row["rpm"], row["own_rate"], row["litellm"]) == (5, 1000, None, True, None)
    assert await limits(db) == {(*subject[:3], "*"): (1000, None)}
    await save(db, litellm, subject, {"model": "*", "reset": True})
    assert (await budgets(db), await limits(db)) == ({}, {})
    assert {c[0] for c in litellm.mock_calls} == {"get_model_info"}


async def test_no_rate_for_one_member_is_kept_against_litellms_common_one(db, litellm):
    await common(db, budget=None, tpm=1000, rpm=None)
    like_litellm(litellm, db)
    await save(db, litellm, HONG, {"model": "*", "tpm": None, "rpm": None})
    assert await limits(db) == {("team_user", "team-x", "HONG", "*"): (None, None)}
    row = (await rows(db, litellm, HONG))["*"]
    assert (row["tpm"], row["own_rate"], row["other_tpm"], row["litellm"]["tpm"]) == (None, True, 1000, None)


async def test_members_with_a_rate_in_litellm_keep_it_when_each_member_gets_one(db, litellm):
    await common(db, budget=50, tpm=None, rpm=100)
    await own(db, "HONG", rpm=200)
    await own(db, "KIM", budget=80, rpm=100)  # only the budget is their own
    like_litellm(litellm, db)
    await save(db, litellm, EACH, {"model": "*", "tpm": None, "rpm": 50})
    each, hong = ("team_user", "team-x", "", "*"), ("team_user", "team-x", "HONG", "*")
    assert await limits(db) == {each: (None, 50), hong: (None, 200)}
    held = {user_id: now.rate for user_id, now in (await members_totals(db, "team-x", ["HONG", "KIM"])).items()}
    assert held == {"HONG": (None, 200), "KIM": (None, 50)}
    assert await budgets(db) == {}, "a rate says nothing about budgets"
    # From now on the list of rules says who has an own one.
    await db.execute(text("DELETE FROM custom_model_rate_limit WHERE user_id = 'HONG'"))
    await save(db, litellm, EACH, {"model": "*", "tpm": None, "rpm": 40})
    assert await limits(db) == {each: (None, 40)}


async def test_a_member_without_a_limit_in_litellm_keeps_that_too(db, litellm):
    await common(db, budget=50, tpm=100, rpm=None)
    await own(db, "HONG", budget=80)
    await save(db, litellm, EACH, {"model": "*", "tpm": 50, "rpm": None})
    assert (await limits(db))["team_user", "team-x", "HONG", "*"] == (None, None)


async def test_no_limit_for_one_member_against_a_default_only_the_portal_knows(db, litellm):
    await budget(db, Subject("team_user"), "*", 30)
    await save(db, litellm, HONG, {"model": "*", "budget": None})
    assert (await budgets(db))["team_user", "team-x", "HONG", "*"] is None
    # Otherwise a budget the team gets later would hold them in LiteLLM.
    litellm.patch_team_member.assert_awaited_once_with(
        "team-x", "HONG", max_budget_in_team=10**9
    )


async def test_no_limit_for_one_member_against_litellms_common_value(db, litellm):
    await common(db, budget=50)
    await save(db, litellm, HONG, {"model": "*", "budget": None})
    assert await budgets(db) == {("team_user", "team-x", "HONG", "*"): None}
    row = (await rows(db, litellm, HONG))["*"]
    assert (row["budget"], row["own_budget"], row["other_budget"]) == (None, True, 50)


async def test_members_with_a_budget_in_litellm_keep_it_when_each_member_gets_one(db, litellm):
    await common(db, budget=50)
    await own(db, "HONG", budget=120)
    await own(db, "KIM", tpm=5)  # follows the team's budget
    await save(db, litellm, EACH, {"model": "*", "budget": 30})
    each, hong = ("team_user", "team-x", "", "*"), ("team_user", "team-x", "HONG", "*")
    assert await budgets(db) == {each: 30, hong: 120}
    # From now on the list of rules says who has an own one.
    await db.execute(text("DELETE FROM custom_model_budget WHERE user_id = 'HONG'"))
    await save(db, litellm, EACH, {"model": "*", "budget": 20})
    assert await budgets(db) == {each: 20}


@pytest.mark.parametrize(("held", "kept"), [(10**9, None), (0, 0)])
async def test_no_limit_and_nothing_in_litellm_are_kept_too(db, litellm, held, kept):
    await own(db, "HONG", budget=held)
    await save(db, litellm, EACH, {"model": "*", "budget": 30})
    assert (await budgets(db))["team_user", "team-x", "HONG", "*"] == kept


async def test_a_raised_member_keeps_the_budget_from_before_the_raise(db, litellm):
    await own(db, "HONG", budget=150)
    await raise_for_a_time(db, 150)
    await save(db, litellm, EACH, {"model": "*", "budget": 30})
    assert (await budgets(db))["team_user", "team-x", "HONG", "*"] == 50


async def test_an_own_new_budget_counts_more_than_the_one_in_litellm(db, litellm):
    await own(db, "HONG", budget=120)
    await own(db, "KIM", budget=130)
    await budget(db, HONG, "*", 70)
    await save(db, litellm, EACH, {"model": "*", "budget": 30})
    found = await budgets(db)
    assert found["team_user", "team-x", "HONG", "*"] == 70
    assert found["team_user", "team-x", "KIM", "*"] == 130


async def test_a_reset_total_goes_to_litellm_too(db, litellm):
    await budget(db, HONG, "*", 30)
    await save(db, litellm, HONG, {"model": "*", "reset": True})
    assert await budgets(db) == {}
    assert litellm.patch_team_member.await_args.kwargs["max_budget_in_team"] is None


async def test_what_litellm_has_no_place_for_stays_here(db, litellm):
    await save(db, litellm, PERSON, {"model": "*", "budget": 5})
    await save(db, litellm, Subject("team"), {"model": "*", "budget": 7})
    assert await budgets(db) == {("user", "", "HONG", "*"): 5, ("team", "", "", "*"): 7}
    assert {c[0] for c in litellm.mock_calls} == {"get_model_info"}


async def test_a_refusal_of_litellm_changes_nothing(db, litellm):
    await budget(db, TEAM, "*", 100)
    litellm.update_team.side_effect = httpx.HTTPStatusError(
        "bad", request=httpx.Request("POST", "http://litellm"), response=httpx.Response(400, text="soft_budget")
    )
    with pytest.raises(HTTPException) as refused:
        await save(db, litellm, TEAM, {"model": "*", "budget": 5, "tpm": 5, "rpm": 5}, {"model": "glm-5", "budget": 5})
    assert refused.value.status_code == 502
    assert (await budgets(db), await limits(db)) == ({("team", "team-x", "", "*"): 100}, {})


@pytest.mark.parametrize(
    "bad",
    [
        {"model": "*", "budget": -1},
        {"model": "*", "budget": 0.001},
        {"model": "*", "budget": 10**9},
        {"model": "*", "budget": "NaN"},
        {"model": "*", "tpm": 0, "rpm": 1},
        {"model": "*", "tpm": 10**12, "rpm": 1},
        {"model": "*", "tpm": 5},
        {"model": "*", "reset": True, "budget": 5},
        {"model": "*"},
        {"model": ""},
    ],
)
def test_bad_changes_are_refused(bad):
    with pytest.raises(ValidationError):
        Change(**bad)


async def test_changes_that_do_not_fit_the_table_are_refused(db, litellm):
    for subject, changes in (
        (TEAM, [{"model": "glm-5", "budget": 1}, {"model": "glm-5", "budget": 2}]),
        (TEAM, [{"model": "made-up", "budget": 1}]),
    ):
        with pytest.raises(HTTPException) as refused:
            await save(db, litellm, subject, *changes)
        assert refused.value.status_code == 422
    assert await budgets(db) == {}


# ─── An access group ──────────────────────────────────────────

VIP, EVERYONE = Subject("group", "vip"), Subject("group", "everyone")


async def test_the_table_of_a_group(db, litellm):
    """Its models, and what still has a value. Without the group's own the default of a person applies."""
    await budget(db, Subject("user"), "glm-5", 10)
    await budget(db, Subject("team"), "glm-5", 99)
    await limit(db, VIP, "old", tpm=5)
    await budget(db, Subject("team", "vip"), "glm-5", 7)  # a team of that name
    answer = await table(db, litellm, VIP)
    assert (answer["scope"], answer["team_id"], answer["name"], answer["boost"]) == ("group", "vip", "vip", None)
    assert [(r["model"], r["usable"], r["spent"]) for r in answer["rows"]] == [
        ("*", True, None),
        ("glm-5", True, None),
        ("old", False, None),
    ]
    row = answer["rows"][1]
    assert (row["budget"], row["own_budget"], row["other_budget"], row["budget_from"]) == (10, False, 10, None)
    await save(db, litellm, VIP, {"model": "glm-5", "budget": 50, "tpm": 5, "rpm": None})
    row = (await rows(db, litellm, VIP))["glm-5"]
    assert (row["budget"], row["own_budget"], row["other_budget"], row["tpm"]) == (50, True, 10, 5)


async def test_an_emptied_value_of_a_group_stays_only_where_another_would_apply(db, litellm):
    """Someone may be in two groups: no limit in one must not become the value of the other."""
    nothing = {"budget": None, "tpm": None, "rpm": None}
    await save(db, litellm, VIP, {"model": "*", **nothing}, {"model": "glm-5", **nothing})
    assert (await budgets(db), await limits(db)) == ({}, {})
    await budget(db, EVERYONE, "glm-5", 5)
    await limit(db, EVERYONE, "*", tpm=5)
    await save(db, litellm, VIP, {"model": "*", **nothing}, {"model": "glm-5", **nothing})
    assert await budgets(db) == {(*EVERYONE[:3], "glm-5"): 5, (*VIP[:3], "glm-5"): None}
    assert await limits(db) == {(*EVERYONE[:3], "*"): (5, None), (*VIP[:3], "*"): (None, None)}
    await save(db, litellm, VIP, {"model": "*", "reset": True}, {"model": "glm-5", "reset": True})
    assert (await budgets(db)).keys() == {(*EVERYONE[:3], "glm-5")}
    await db.execute(text("UPDATE custom_model_budget SET nanos = NULL"))
    await save(db, litellm, VIP, {"model": "glm-5", "budget": None})
    assert (*VIP[:3], "glm-5") not in await budgets(db), "no limit there either"


# ─── A raise for a time ───────────────────────────────────────


async def test_while_a_budget_is_raised_its_set_value_cannot_change(db, litellm):
    await raise_for_a_time(db, 150)
    for change in ({"budget": 5}, {"reset": True}):
        with pytest.raises(HTTPException) as refused:
            await save(db, litellm, HONG, {"model": "*", **change})
        assert refused.value.status_code == 409
    await save(db, litellm, HONG, {"model": "*", "tpm": 5, "rpm": 5}, {"model": "glm-5", "budget": 5})
    assert await budgets(db) == {("team_user", "team-x", "HONG", "glm-5"): 5}
    boost = (await table(db, litellm, HONG))["boost"]
    assert boost["budget"] == 150 and boost["expires_at"]


async def test_the_table_shows_the_set_value_while_it_is_raised(db, litellm):
    await budget(db, HONG, "*", 50)
    await own(db, budget=150)
    await raise_for_a_time(db, 150)
    row = (await rows(db, litellm, HONG))["*"]
    assert (row["budget"], row["litellm"]["state"]) == (50, "same")
    await db.execute(text("UPDATE custom_member_budget_boost SET status = 'cancelled'"))
    assert (await table(db, litellm, HONG))["boost"] is None


# ─── Budgets other screens change in LiteLLM ──────────────────


async def test_a_change_in_litellm_is_followed_only_where_a_new_total_applies(db):
    assert await follow_litellm(db, TEAM, "SYSTEM", budget=70) is None
    await budget(db, Subject("team"), "*", None)
    assert await follow_litellm(db, TEAM, "SYSTEM", budget=70) is None
    await budget(db, Subject("team_user"), "*", 30)
    assert (await follow_litellm(db, HONG, "SYSTEM", budget=70)).period == "1mo"
    assert (await budgets(db))["team_user", "team-x", "HONG", "*"] == 70
    assert await follow_litellm(db, HONG, "SYSTEM", budget=80.5)
    assert (await budgets(db))["team_user", "team-x", "HONG", "*"] == 80.5


async def test_a_budget_removed_in_litellm(db):
    await budget(db, TEAM, "*", 30)
    await follow_litellm(db, TEAM, "SYSTEM", budget=None)
    assert await budgets(db) == {}
    await budget(db, Subject("team"), "*", 20)
    await follow_litellm(db, TEAM, "SYSTEM", budget=None)
    assert (await budgets(db))["team", "team-x", "", "*"] is None
    # An own "no limit" is a value of the new kind too.
    assert await follow_litellm(db, TEAM, "SYSTEM", budget=5)
    assert (await budgets(db))["team", "team-x", "", "*"] == 5


async def test_a_rate_changed_in_litellm_is_followed_only_where_a_new_one_applies(db):
    of_hong = ("team_user", "team-x", "HONG", "*")
    await follow_rate(db, HONG, "SYSTEM", {"tpm_limit": 70, "rpm_limit": 7})
    await limit(db, Subject("team_user"), "*")  # "no limit"
    await follow_rate(db, HONG, "SYSTEM", {"tpm_limit": 70})
    assert of_hong not in await limits(db)
    await limit(db, EACH, "*", tpm=30, rpm=3)
    await follow_rate(db, HONG, "SYSTEM", {"max_budget": 5})
    assert of_hong not in await limits(db)
    await follow_rate(db, HONG, "SYSTEM", {"tpm_limit": 70})
    assert (await limits(db))[of_hong] == (70, 3), "what was not changed stays what applied"
    await follow_rate(db, HONG, "SYSTEM", {"rpm_limit": None})
    assert (await limits(db))[of_hong] == (70, None)
    await follow_rate(db, HONG, "SYSTEM", {"tpm_limit": 10**12})
    assert (await limits(db))[of_hong] == (None, None), "no limit, against the one for each member"
    await db.execute(text("DELETE FROM custom_model_rate_limit WHERE user_id = ''"))
    await follow_rate(db, HONG, "SYSTEM", {"rpm_limit": None})
    assert await limits(db) == {}


async def test_a_rate_sent_as_it_already_applies_is_no_own_one(db):
    """Dialogs send TPM and RPM along with a budget. Who only got a budget goes on following the others."""
    of_hong = ("team_user", "team-x", "HONG", "*")
    await limit(db, EACH, "*", tpm=30, rpm=3)
    await follow_rate(db, HONG, "SYSTEM", {"tpm_limit": 30, "rpm_limit": 3})
    await follow_rate(db, HONG, "SYSTEM", {"rpm_limit": 3})
    assert of_hong not in await limits(db)
    await limit(db, HONG, "*", tpm=70, rpm=7)
    await follow_rate(db, HONG, "SYSTEM", {"tpm_limit": 30, "rpm_limit": 3})
    assert (await limits(db))[of_hong] == (30, 3), "an own one stays an own one"


async def test_a_rate_changed_in_litellm_counts_against_the_persons_groups(db):
    await limit(db, VIP, "*", tpm=30, rpm=3)
    await follow_rate(db, PERSON, "SYSTEM", {"tpm_limit": 70})
    await follow_rate(db, PERSON, "SYSTEM", {"tpm_limit": 70}, groups=["everyone"])
    assert await limits(db) == {(*VIP[:3], "*"): (30, 3)}
    await follow_rate(db, PERSON, "SYSTEM", {"tpm_limit": 70}, groups=["everyone", "vip"])
    assert (await limits(db))[*PERSON[:3], "*"] == (70, 3)

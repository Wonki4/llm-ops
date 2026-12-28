"""A model that is outside the total of all models: who decides it, what is saved, and what every screen adds up."""

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select, text

from app.api.model_rate_limits import rules_for_gateway
from app.clients.litellm import get_litellm_client
from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_personal_budget import CustomPersonalBudgetRequest
from app.db.models.custom_user import GlobalRole
from app.main import app
from app.services.model_budgets import DOLLAR, Subject
from app.services.people_budgets import count_people, crowded, people_rows
from app.services.personal_budget_requests import page_of
from app.services.subject_limits import Change
from tests.conftest import KEY1, KEY2, person, sign_in
from tests.test_subject_limits import (  # noqa: F401
    EACH,
    HONG,
    KEY,
    PERSON,
    PERSONAL_KEY,
    TEAM,
    budget,
    budgets,
    limit,
    limits,
    litellm,
    rows,
    save,
    spend,
    table,
)

EVERYONE, OF_KEYS = Subject("user"), Subject("key")
VIP, DEV = Subject("group", "vip"), Subject("group", "dev")
ALL = {"budget": None, "tpm": None, "rpm": None}


@pytest.fixture(autouse=True)
async def hong(db):
    """In two groups, with $12 spent on personal keys, of it $5 on glm-5."""
    await db.execute(text("""INSERT INTO "LiteLLM_UserTable"(user_id, models) VALUES ('HONG', '{dev,vip,qwen}')"""))
    await db.commit()
    await spend(db, KEY2, "HONG", "", 5)
    await spend(db, KEY2, "HONG", "", 7, "qwen")
    await spend(db, KEY1, "HONG", "team-x", 100)


async def marks(db):
    """The rows that take a model out, by whom."""
    found = await db.scalars(select(Budget).where(Budget.outside_total).execution_options(populate_existing=True))
    return {(b.scope, b.team_id or b.user_id, b.model) for b in found}


async def shown(db, litellm, subject=PERSON, model="glm-5"):  # noqa: F811
    row = (await rows(db, litellm, subject))[model]
    return tuple(row[name] for name in ("outside_total", "budget", "tpm", "rpm"))


async def total(db, litellm, subject=PERSON):  # noqa: F811
    row = (await rows(db, litellm, subject))["*"]
    return row["spent"], row["without"]


# ─── Whose word counts ────────────────────────────────────────


async def test_the_budget_that_applies_says_whether_a_model_is_outside(db, litellm):  # noqa: F811
    await budget(db, EVERYONE, "glm-5", 3, outside=True)
    assert await shown(db, litellm) == (True, 3, None, None)
    assert await total(db, litellm) == (7, ["glm-5"])
    await budget(db, VIP, "glm-5", None)
    assert await shown(db, litellm) == (False, None, None, None)
    assert await total(db, litellm) == (12, [])
    await budget(db, DEV, "glm-5", 2, outside=True)
    assert await shown(db, litellm) == (True, 2, None, None), "that group comes first, though it gives less"
    await budget(db, PERSON, "glm-5", 9)
    assert await shown(db, litellm) == (False, 9, None, None)
    row = (await rows(db, litellm, PERSON))["glm-5"]
    assert (row["other_outside_total"], row["other_budget"]) == (True, 2)
    assert await total(db, litellm) == (12, [])


async def test_tpm_and_rpm_are_of_the_groups_that_take_it_out(db, litellm):  # noqa: F811
    await limit(db, DEV, "glm-5", tpm=None, rpm=900)
    await limit(db, VIP, "glm-5", tpm=100, rpm=5)
    await limit(db, VIP, "qwen", tpm=3)
    await limit(db, DEV, "qwen", tpm=4)
    assert await shown(db, litellm) == (False, None, None, 900)
    await budget(db, VIP, "glm-5", 50, outside=True)
    assert await shown(db, litellm) == (True, 50, 100, 5)
    assert await shown(db, litellm, model="qwen") == (False, None, 4, None)
    await budget(db, PERSON, "glm-5", 9)
    assert await shown(db, litellm) == (False, 9, 100, 5), "what was shown stays when one value is changed"


# ─── Saving ───────────────────────────────────────────────────


@pytest.mark.parametrize("subject", [EVERYONE, VIP, PERSON])
async def test_a_row_that_is_taken_out_stores_all_it_shows(db, litellm, subject):  # noqa: F811
    await save(db, litellm, subject, {"model": "glm-5", "outside_total": True})
    assert await budgets(db) == {(*subject[:3], "glm-5"): None}, "no limit, though nothing else would apply"
    assert await limits(db) == {(*subject[:3], "glm-5"): (None, None)}
    assert await marks(db) == {(subject.scope, subject.team_id or subject.user_id, "glm-5")}
    assert await shown(db, litellm, subject) == (True, None, None, None)


async def test_the_values_of_the_default_become_the_groups_own(db, litellm):  # noqa: F811
    await budget(db, EVERYONE, "glm-5", 1234567.89, "10d")
    await limit(db, EVERYONE, "glm-5", tpm=100, rpm=5)
    await save(db, litellm, VIP, {"model": "glm-5", "outside_total": True})
    await db.execute(text("DELETE FROM custom_model_budget WHERE scope = 'user'"))
    await db.execute(text("DELETE FROM custom_model_rate_limit WHERE scope = 'user'"))
    assert await shown(db, litellm, VIP) == (True, 1234567.89, 100, 5)
    row = (await rows(db, litellm, VIP))["glm-5"]
    assert (row["period"], row["own_budget"], row["own_rate"]) == ("10d", True, True)


async def test_what_is_typed_and_the_mark_together(db, litellm):  # noqa: F811
    await budget(db, EVERYONE, "glm-5", 10)
    await save(db, litellm, VIP, {"model": "glm-5", "budget": 500, "period": "7d", "outside_total": True})
    assert await shown(db, litellm, VIP) == (True, 500, None, None)
    assert (*VIP[:3], "glm-5") in await limits(db)
    await save(db, litellm, VIP, {"model": "glm-5", "tpm": 7, "rpm": None, "budget": None})
    assert await shown(db, litellm, VIP) == (True, None, 7, None), "an older screen does not know the mark"
    await save(db, litellm, VIP, {"model": "glm-5", "tpm": None, "rpm": None})
    assert (await limits(db))[*VIP[:3], "glm-5"] == (None, None)


async def test_one_person_can_have_another_amount_or_go_back_into_the_total(db, litellm):  # noqa: F811
    await budget(db, VIP, "glm-5", None, outside=True)
    await limit(db, VIP, "glm-5")
    await save(db, litellm, PERSON, {"model": "glm-5", "budget": 30})
    assert await shown(db, litellm) == (True, 30, None, None)
    assert await total(db, litellm) == (7, ["glm-5"])
    await save(db, litellm, PERSON, {"model": "glm-5", "outside_total": False})
    assert await shown(db, litellm) == (False, 30, None, None)
    assert await total(db, litellm) == (12, [])
    await save(db, litellm, PERSON, {"model": "glm-5", "reset": True})
    assert (await marks(db), await shown(db, litellm)) == ({("group", "vip", "glm-5")}, (True, None, None, None))
    assert set(await budgets(db)) == {(*VIP[:3], "glm-5")}
    # Straight from the group's, where it has no limit: the person's own word has to be kept.
    await save(db, litellm, PERSON, {"model": "glm-5", "outside_total": False})
    assert await shown(db, litellm) == (False, None, None, None)
    assert await total(db, litellm) == (12, [])


async def test_only_tpm_of_a_row_that_a_group_takes_out(db, litellm):  # noqa: F811
    await budget(db, VIP, "glm-5", 50, outside=True)
    await save(db, litellm, PERSON, {"model": "glm-5", "tpm": 7, "rpm": None})
    assert await shown(db, litellm) == (True, 50, 7, None)
    assert set(await budgets(db)) == {(*VIP[:3], "glm-5")}, "the budget goes on as the group's, with the mark"


async def test_back_in_the_total_no_limit_is_kept_only_where_something_is_behind(db, litellm):  # noqa: F811
    await save(db, litellm, VIP, {"model": "glm-5", "budget": 5, "outside_total": True})
    await save(db, litellm, VIP, {"model": "glm-5", "outside_total": False})
    assert (await budgets(db), await limits(db)) == ({(*VIP[:3], "glm-5"): 5}, {})
    await save(db, litellm, VIP, {"model": "glm-5", **ALL, "outside_total": True})
    await save(db, litellm, VIP, {"model": "glm-5", "outside_total": False})
    assert (await budgets(db), await limits(db)) == ({}, {})
    await limit(db, EVERYONE, "glm-5", tpm=3)
    await save(db, litellm, VIP, {"model": "glm-5", **ALL, "outside_total": True})
    await save(db, litellm, VIP, {"model": "glm-5", "outside_total": False})
    assert (await budgets(db), (await limits(db))[*VIP[:3], "glm-5"]) == ({}, (None, None))


async def test_the_mark_says_nothing_new_about_a_row_that_does_not_have_it(db, litellm):  # noqa: F811
    await budget(db, EVERYONE, "glm-5", 10)
    await save(db, litellm, VIP, {"model": "glm-5", "outside_total": False})
    assert await budgets(db) == {(*EVERYONE[:3], "glm-5"): 10}
    await save(db, litellm, VIP, {"model": "glm-5", "outside_total": False, "budget": 4})
    assert (await shown(db, litellm, VIP), await limits(db)) == ((False, 4, None, None), {})


@pytest.mark.parametrize("subject", [TEAM, EACH, HONG, KEY, PERSONAL_KEY, OF_KEYS])
async def test_only_the_total_of_people_can_leave_a_model_out(db, litellm, subject):  # noqa: F811
    for outside in (True, False):
        with pytest.raises(HTTPException) as refused:
            await save(db, litellm, subject, {"model": "glm-5", "budget": 5, "outside_total": outside})
        assert refused.value.status_code == 422
    assert await budgets(db) == {}


async def test_the_total_cannot_leave_itself_out(db, litellm):  # noqa: F811
    with pytest.raises(HTTPException) as refused:
        await save(db, litellm, VIP, {"model": "*", "budget": 5, "outside_total": True})
    assert refused.value.status_code == 422
    with pytest.raises(ValidationError):
        Change(model="glm-5", reset=True, outside_total=True)
    with pytest.raises(ValidationError):
        Change(model="glm-5", outside_total=None)


async def test_a_raise_goes_on_when_only_the_mark_changes(db, litellm):  # noqa: F811
    from app.services.subject_limits import raise_budgets

    await budget(db, VIP, "glm-5", 5)
    await raise_budgets(db, db, "HONG", {"glm-5": 20}, by="ADMIN")
    await db.commit()
    await save(db, litellm, PERSON, {"model": "glm-5", "outside_total": True})
    row = (await rows(db, litellm, PERSON))["glm-5"]
    assert (row["budget"], row["raise"]["budget"], row["outside_total"]) == (5, 20, True)


# ─── What is added up ─────────────────────────────────────────


async def test_the_tables_of_groups_name_what_is_out_in_them(db, litellm):  # noqa: F811
    await budget(db, EVERYONE, "qwen", 3, outside=True)
    await budget(db, VIP, "glm-5", 3, outside=True)
    assert await total(db, litellm, EVERYONE) == (None, ["qwen"])
    assert await total(db, litellm, VIP) == (None, ["glm-5"])
    assert await total(db, litellm) == (0, ["glm-5", "qwen"])


async def test_a_total_set_for_a_key_counts_every_model(db, litellm):  # noqa: F811
    await budget(db, VIP, "glm-5", None, outside=True)
    assert await total(db, litellm, PERSONAL_KEY) == (12, [])
    await budget(db, OF_KEYS, "*", 50)
    assert await total(db, litellm, PERSONAL_KEY) == (7, ["glm-5"])
    assert await total(db, litellm, KEY) == (100, []), "a key of a team"
    await budget(db, PERSONAL_KEY, "*", 60)
    assert await total(db, litellm, PERSONAL_KEY) == (12, [])
    assert (await table(db, litellm, PERSONAL_KEY))["left_out"] == ["glm-5"]
    assert (await table(db, litellm, KEY))["left_out"] == []


async def test_people_are_out_of_a_budget_without_what_is_outside(db, litellm):  # noqa: F811
    await budget(db, EVERYONE, "*", 8)
    assert [(c.user_id, c.share) for c in await crowded(db, db)] == [("HONG", 1.5)]
    await budget(db, VIP, "glm-5", 5.5, outside=True)
    row = (await people_rows(db, db, ["HONG"]))["HONG"]
    assert (row["model"], row["spent"], row["budget"]) == ("glm-5", 5, 5.5)
    assert (row["total"]["spent"], row["total"]["budget"]) == (7, 8)
    assert [(c.user_id, c.share) for c in await crowded(db, db)] == [("HONG", 5 / 5.5)]
    assert await count_people(db, db) == {"near": 1, "used_up": 0, "own": 0}
    await db.execute(text("UPDATE custom_model_budget SET nanos = NULL WHERE scope = 'group'"))
    assert [(c.user_id, c.share) for c in await crowded(db, db)] == [("HONG", 7 / 8)]
    await db.execute(text("UPDATE custom_model_budget SET nanos = 10e9 WHERE scope = 'user'"))
    assert await crowded(db, db) == []
    await db.execute(text("DELETE FROM custom_model_budget WHERE scope = 'user'"))
    assert (await people_rows(db, db, ["HONG"]))["HONG"]["spent"] == 7


async def test_a_raise_of_the_total_is_without_it_too(db, litellm):  # noqa: F811
    from app.services.subject_limits import raise_budgets

    await budget(db, EVERYONE, "*", 1)
    await budget(db, VIP, "glm-5", None, outside=True)
    await raise_budgets(db, db, "HONG", {"*": 8}, by="ADMIN")
    assert [(c.user_id, c.share) for c in await crowded(db, db)] == [("HONG", 7 / 8)]
    assert (await people_rows(db, db, ["HONG"]))["HONG"]["share"] == 7 / 8


async def test_a_request_for_more_shows_the_same_amount(db):
    await budget(db, EVERYONE, "*", 8)
    await budget(db, VIP, "glm-5", None, outside=True)
    db.add(CustomPersonalBudgetRequest(user_id="HONG", nanos=20 * DOLLAR, period="1mo", once=False, message=""))
    await db.commit()
    (item,) = (await page_of(db, db, None, "", 1, 20))["items"]
    assert (item["now"]["spent"], item["now"]["budget"]) == (7, 8)


async def test_the_person_sees_what_their_total_leaves_out(client, db):
    await budget(db, EVERYONE, "*", 8)
    await budget(db, OF_KEYS, "*", 50)
    await budget(db, VIP, "glm-5", 6, outside=True)
    await limit(db, EVERYONE, "*", tpm=100)
    await limit(db, DEV, "glm-5", tpm=900)
    await limit(db, VIP, "glm-5", tpm=5)
    sign_in(person("HONG"), db)
    answer = (await client.get("/api/me/model-budgets")).json()
    seen = {
        (s["scope"], s["key_hash"], m["model"]): (m["spent"], m["without"])
        for s in answer["subjects"]
        for m in s["models"]
        if m["budget"]
    }
    assert seen == {
        ("user", "", "*"): (7, ["glm-5"]),
        ("user", "", "glm-5"): (5, []),
        ("key", KEY1, "*"): (100, []),
        ("key", KEY2, "*"): (7, ["glm-5"]),
    }
    await budget(db, PERSONAL_KEY, "*", 60)
    answer = (await client.get("/api/me/model-budgets")).json()
    own = next(s["models"][0] for s in answer["subjects"] if s["key_hash"] == KEY2)
    assert (own["spent"], own["without"]) == (12, [])
    found = (await client.get("/api/me/model-rate-limits")).json()["limits"]
    assert {(r["scope"], r["model"]): (r["tpm"], r["without"]) for r in found} == {
        ("user", "*"): (100, ["glm-5"]),
        ("user", "glm-5"): (5, []),
    }


# ─── The gateways ─────────────────────────────────────────────


async def test_the_gateways_are_told_with_each_budget(db, litellm):  # noqa: F811
    await budget(db, EVERYONE, "*", 8)
    await budget(db, DEV, "glm-5", None)
    await budget(db, VIP, "glm-5", 6, outside=True)
    answer = await rules_for_gateway(db, db, litellm)
    assert {(b["scope"], b["model"]): b["outside_total"] for b in answer["budgets"] if b["team_id"] != "dev"} == {
        ("user", "*"): False,
        ("group", "glm-5"): True,
    }
    assert answer["budget_groups"] == {"glm-5": ["vip", "dev"]}


async def test_a_raised_model_stays_outside(db, litellm):  # noqa: F811
    from app.services.subject_limits import raise_budgets

    await budget(db, VIP, "glm-5", 6, outside=True)
    await raise_budgets(db, db, "HONG", {"glm-5": 20}, by="ADMIN")
    (raised,) = [b for b in (await rules_for_gateway(db, db, litellm))["budgets"] if b["scope"] == "user"]
    assert (raised["user_id"], raised["nanos"], raised["outside_total"]) == ("HONG", 20 * DOLLAR, True)


async def test_the_routes_take_and_give_the_mark(client, db, litellm):  # noqa: F811
    app.dependency_overrides[get_litellm_client] = lambda: litellm
    sign_in(person("ADMIN", GlobalRole.SUPER_USER), db)
    path, rows = "/api/admin/limits/groups/vip", [{"model": "glm-5", "outside_total": True}]
    answer = await client.put(path, json={"rows": rows})
    assert answer.status_code == 200, answer.text
    of_all, of_model = answer.json()["rows"]
    assert (of_all["without"], of_model["outside_total"]) == (["glm-5"], True)
    answer = await client.put("/api/admin/limits/defaults/team", json={"rows": rows})
    assert (answer.status_code, answer.json()["detail"]) == (
        422,
        "Only people and access groups can have models outside the total",
    )

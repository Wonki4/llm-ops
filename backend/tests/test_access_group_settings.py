"""The access groups the portal remembers, the one everybody gets, and what a person was given."""

import pytest
from sqlalchemy import select, text

from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_model_rate_limit import CustomModelRateLimit as RateLimit
from app.services.access_group_settings import (
    KeptGroups,
    forget_group,
    granted_to,
    groups_with_values,
    kept_groups,
    save_default,
    save_names,
)


async def value(db, group, table=Budget, model="glm-5", scope="group"):
    db.add(table(model=model, scope=scope, team_id=group))
    await db.commit()


async def grant(db, user_id, *models):
    await db.execute(
        text('INSERT INTO "LiteLLM_UserTable"(user_id, models) VALUES (:id, :models)'),
        {"id": user_id, "models": list(models)},
    )


async def test_the_names_and_the_group_for_everybody_are_kept(db):
    assert await kept_groups(db) == KeptGroups((), None)
    await save_names(db, ["b", "a", "b"], "ADMIN")
    await save_default(db, "everyone", "ADMIN")
    assert await kept_groups(db) == KeptGroups(("b", "a"), "everyone")
    await save_names(db, ["a"], "KIM")
    await save_default(db, None, "KIM")
    assert await kept_groups(db) == KeptGroups(("a",), None)


async def test_a_broken_setting_has_no_names(db):
    await db.execute(text("INSERT INTO custom_portal_settings(key, value) VALUES ('access_group_order', '{\"a\"')"))
    assert await kept_groups(db) == KeptGroups((), None)


async def test_a_group_has_values_by_a_budget_or_a_limit(db):
    await value(db, "with-budget")
    await value(db, "with-limit", RateLimit)
    await value(db, "team-x", scope="team")
    assert await groups_with_values(db) == {"with-budget", "with-limit"}


@pytest.mark.usefixtures("servings")
async def test_a_forgotten_group_leaves_nothing_behind(db):
    for table in (Budget, RateLimit):
        await value(db, "vip", table)
        await value(db, "other", table)
        await value(db, "vip", table, scope="team")
    await save_names(db, ["vip", "other"], "ADMIN")
    await forget_group(db, "vip")
    assert await kept_groups(db) == KeptGroups(("other",), None)
    assert await groups_with_values(db) == {"other"}
    assert len(list(await db.scalars(select(Budget).where(Budget.team_id == "vip")))) == 1, "the team of that name"


async def test_what_people_were_given(db):
    await grant(db, "HONG", "everyone", "developers", "glm-5")
    await grant(db, "KIM", "all-proxy-models", "developers")
    await grant(db, "LEE", "no-default-models")
    found = await granted_to(db, ["HONG", "KIM", "LEE", "NOBODY"])
    assert found == {"HONG": ["everyone", "developers", "glm-5"], "KIM": ["developers"], "LEE": []}

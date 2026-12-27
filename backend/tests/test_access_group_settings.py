"""The order of the access groups, the one everybody gets, and the groups a person is in."""

import pytest
from sqlalchemy import select, text

from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_model_rate_limit import CustomModelRateLimit as RateLimit
from app.services.access_group_settings import (
    GroupOrder,
    forget_group,
    group_order,
    groups_of,
    groups_with_values,
    save_default,
    save_order,
)


async def value(db, group, table=Budget, model="glm-5", scope="group"):
    db.add(table(model=model, scope=scope, team_id=group))
    await db.commit()


async def grant(db, user_id, *models):
    await db.execute(
        text('INSERT INTO "LiteLLM_UserTable"(user_id, models) VALUES (:id, :models)'),
        {"id": user_id, "models": list(models)},
    )


@pytest.mark.parametrize(
    ("order", "sorted_"),
    [
        (GroupOrder((), None), ["a", "b", "c", "everyone"]),
        (GroupOrder(("c", "a"), None), ["c", "a", "b", "everyone"]),
        (GroupOrder(("b", "gone"), "everyone"), ["b", "a", "c", "everyone"]),
        (GroupOrder(("everyone", "b"), "everyone"), ["b", "a", "c", "everyone"]),
        (GroupOrder(("b",), "a"), ["b", "c", "everyone", "a"]),
    ],
)
def test_listed_groups_come_first_and_the_one_for_everybody_last(order, sorted_):
    assert order.sort({"everyone", "a", "b", "c"}) == sorted_


async def test_the_order_and_the_group_for_everybody_are_kept(db):
    assert await group_order(db) == GroupOrder((), None)
    await save_order(db, ["b", "a", "b"], "ADMIN")
    await save_default(db, "everyone", "ADMIN")
    assert await group_order(db) == GroupOrder(("b", "a"), "everyone")
    await save_order(db, ["a"], "KIM")
    await save_default(db, None, "KIM")
    assert await group_order(db) == GroupOrder(("a",), None)


async def test_a_broken_setting_is_no_order(db):
    await db.execute(text("INSERT INTO custom_portal_settings(key, value) VALUES ('access_group_order', '{\"a\"')"))
    assert await group_order(db) == GroupOrder((), None)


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
    await save_order(db, ["vip", "other"], "ADMIN")
    await forget_group(db, "vip")
    assert await group_order(db) == GroupOrder(("other",), None)
    assert await groups_with_values(db) == {"other"}
    assert len(list(await db.scalars(select(Budget).where(Budget.team_id == "vip")))) == 1, "the team of that name"


async def test_the_groups_of_people_in_order(db):
    await save_order(db, ["researchers", "developers"], "ADMIN")
    await save_default(db, "everyone", "ADMIN")
    await grant(db, "HONG", "everyone", "developers", "researchers")
    await grant(db, "KIM", "all-proxy-models", "developers")
    await grant(db, "LEE", "no-default-models")
    assert await groups_of(db, db, ["HONG", "KIM", "LEE", "NOBODY"]) == {
        "HONG": ("researchers", "developers", "everyone"),
        "KIM": ("developers",),
        "LEE": (),
        "NOBODY": (),
    }

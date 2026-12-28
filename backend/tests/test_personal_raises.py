"""More for one person until the period of their budget ends: for the gateways, in the tables, and when it is over."""

from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.api import model_budgets as my_budgets
from app.api import model_rate_limits as rules_api
from app.api.model_rate_limits import rules_for_gateway
from app.clients.litellm import get_litellm_client
from app.db.models.custom_user import GlobalRole
from app.db.session import get_litellm_db
from app.main import app
from app.services import model_budgets, people_budgets, subject_limits
from app.services.model_budgets import DOLLAR
from app.services.people_budgets import crowded, people_rows
from app.services.subject_limits import Change, save_rows
from tests.conftest import person, sign_in
from tests.test_people_budgets import AT, EVERYONE, group, known, someone, used
from tests.test_subject_limits import budget, budgets, litellm  # noqa: F401

ADMIN = person("ADMIN", GlobalRole.SUPER_USER)
USER = "/api/admin/limits/users/A"
RAISE = f"{USER}/raise"
A = someone("A")


class Clock:
    def __init__(self):
        self.now = AT

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The time everywhere a period is looked at."""
    clock = Clock()

    class Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.now.astimezone(tz)

    monkeypatch.setattr(model_budgets, "_now", clock)
    monkeypatch.setattr(people_budgets, "_now", clock)
    for module in (subject_limits, rules_api, my_budgets):
        monkeypatch.setattr(module, "datetime", Now)
    return clock


@pytest.fixture
async def portal(client, db, litellm):  # noqa: F811
    app.dependency_overrides[get_litellm_client] = lambda: litellm
    sign_in(ADMIN, db)
    await known(db, "A", ["vip", "dev"])
    await used(db, "A", 10)
    return client


async def lift(client, *rows, path=RAISE):
    return await client.put(path, json={"rows": [{"model": m, "budget": b} for m, b in rows]})


async def told(db, litellm, model="*", user="A"):  # noqa: F811
    """The person's own budget in the rules of the gateways."""
    answer = await rules_for_gateway(db, db, litellm)
    found = [b for b in answer["budgets"] if (b["scope"], b["user_id"], b["model"]) == ("user", user, model)]
    assert all(b["cycle"] in answer["windows"] for b in found)
    return [(b["nanos"] / DOLLAR, b["cycle"]) for b in found]


def row(answer, model="*"):
    return next(r for r in answer.json()["rows"] if r["model"] == model)


# ─── What the gateways are told ───────────────────────────────


@pytest.mark.parametrize(("subject", "source"), [(EVERYONE, "default"), (group("dev"), "group"), (A, "own")])
async def test_the_gateways_hold_the_raised_amount_until_the_period_ends(portal, db, litellm, clock, subject, source):  # noqa: F811
    await budget(db, subject, "*", 10, "7d")
    before = await told(db, litellm)
    answer = await lift(portal, ("*", 20))
    assert answer.status_code == 200, answer.text
    assert await told(db, litellm) == [(20, "7d")]
    shown = row(answer)
    assert (shown["budget"], shown["own_budget"]) == (10, source == "own")
    assert shown["raise"] == {"budget": 20, "until": "2027-01-04"}
    clock.now = datetime(2027, 1, 3, 14, 59, 59, tzinfo=UTC)
    assert await told(db, litellm) == [(20, "7d")]
    clock.now = datetime(2027, 1, 3, 15, tzinfo=UTC)  # Monday in Seoul
    assert await told(db, litellm) == before
    assert row(await portal.get(USER))["raise"] is None


async def test_a_raise_of_one_model(portal, db, litellm):  # noqa: F811
    await budget(db, EVERYONE, "*", 100)
    await budget(db, group("dev"), "glm-5", 3, "10d", date(2026, 12, 20))
    assert (await lift(portal, ("glm-5", 12.5))).status_code == 200
    assert await told(db, litellm, "glm-5") == [(12.5, "10d@2026-12-20")]
    assert await told(db, litellm) == []
    shown = row(await portal.get(USER), "glm-5")
    assert (shown["budget"], shown["raise"]) == (3, {"budget": 12.5, "until": "2026-12-30"})


async def test_a_raise_is_of_the_largest_budget_of_several_groups(portal, db, litellm):  # noqa: F811
    """The gateways, the table and the list all mean the same one."""
    await budget(db, EVERYONE, "*", 1000)
    await budget(db, group("dev"), "*", 100)
    await budget(db, group("vip"), "*", 5, "1d")
    answer = await lift(portal, ("*", 20))
    assert answer.status_code == 200, answer.text
    shown = row(answer)
    assert (shown["budget"], shown["period"], shown["budget_from"]) == (5, "1d", "vip")
    assert shown["raise"] == {"budget": 20, "until": "2026-12-29"}
    assert await told(db, litellm) == [(20, "1d")]
    assert (await people_rows(db, db, ["A"]))["A"]["budget"] == 20
    await db.execute(text("DELETE FROM custom_model_budget WHERE team_id = 'vip'"))
    assert await told(db, litellm) == [], "it was for a day, and now a month counts"


async def test_a_budget_of_hours_says_the_moment(portal, db):
    await budget(db, EVERYONE, "*", 10, "6h")
    assert row(await lift(portal, ("*", 20)))["raise"] == {"budget": 20, "until": "2026-12-28T18:00:00+09:00"}


async def test_what_applies_may_become_more_than_the_raise(portal, db, litellm):  # noqa: F811
    await budget(db, EVERYONE, "*", 10)
    await lift(portal, ("*", 20))
    await budget(db, group("dev"), "*", 50)
    assert await told(db, litellm) == [], "their group has more now"
    assert row(await portal.get(USER))["raise"] is None
    await db.execute(text("UPDATE custom_model_budget SET nanos = NULL WHERE scope = 'group'"))
    assert await told(db, litellm) == []
    await db.execute(text("DELETE FROM custom_model_budget WHERE scope = 'group'"))
    assert await told(db, litellm) == [(20, "1mo")]
    await db.execute(text("DELETE FROM custom_model_budget"))
    assert await told(db, litellm) == [], "nobody gets a budget through a raise"


async def test_litellms_database_is_asked_only_when_a_group_may_count(portal, db, litellm):  # noqa: F811
    gone = AsyncMock()
    gone.execute.side_effect = OperationalError("", {}, Exception("LiteLLM's database is away"))
    await budget(db, EVERYONE, "*", 10)
    await budget(db, group("dev"), "glm-5", 50)
    await rules_for_gateway(db, gone, litellm)
    await lift(portal, ("*", 20))
    await rules_for_gateway(db, gone, litellm)
    assert not gone.execute.called
    await budget(db, group("dev"), "*", 5)
    answer = await rules_for_gateway(db, gone, litellm)
    assert gone.execute.called
    theirs = [b["nanos"] for b in answer["budgets"] if b["user_id"] == "A"]
    assert theirs == [20 * DOLLAR], "the gateways still get their rules"
    for more in (50, None):
        await db.execute(text("DELETE FROM custom_model_budget WHERE scope = 'group'"))
        await budget(db, group("dev"), "*", more)
        answer = await rules_for_gateway(db, gone, litellm)
        assert [b for b in answer["budgets"] if b["user_id"] == "A"] == [], "they may be in the group that has more"


async def test_a_raise_is_for_the_period_it_was_given_in(portal, db, litellm, clock):  # noqa: F811
    """$20 for a month is not $20 for each day, when the budget is for a day by now."""
    await budget(db, EVERYONE, "*", 10)
    await lift(portal, ("*", 20))
    await db.execute(text("UPDATE custom_model_budget SET period = '1d', nanos = 1000000000"))
    assert await told(db, litellm) == []
    assert row(await portal.get(USER))["raise"] is None
    assert [(c.user_id, c.share) for c in await crowded(db, db)] == [("A", 10)]
    assert (await people_rows(db, db, ["A"]))["A"]["budget"] == 1
    await db.execute(text("UPDATE custom_model_budget SET period = '1mo'"))
    assert await told(db, litellm) == [(20, "1mo")]


async def test_a_raise_for_a_month_is_not_for_its_last_day(portal, db, litellm, clock):  # noqa: F811
    """A day, a week and a month can end at the same moment."""
    await budget(db, EVERYONE, "*", 10)
    assert (await lift(portal, ("*", 300))).status_code == 200
    await budget(db, group("vip"), "*", 4, "1d")
    clock.now = datetime(2026, 12, 31, 6, tzinfo=UTC)
    assert await told(db, litellm) == []
    assert row(await portal.get(USER))["raise"] is None
    assert (await people_rows(db, db, ["A"]))["A"]["total"]["budget"] == 4
    sign_in(person("A"), db)
    mine = (await portal.get("/api/me/model-budgets")).json()["subjects"][0]["models"][0]
    assert (mine["budget"], mine["raised_until"]) == (4, None)


async def test_a_raise_waits_while_nobody_knows_whether_a_group_has_more_a_day(portal, db, litellm):  # noqa: F811
    gone = AsyncMock()
    gone.execute.side_effect = OperationalError("", {}, Exception("LiteLLM's database is away"))
    await budget(db, EVERYONE, "*", 20)
    await lift(portal, ("*", 50))
    for dollars, period, goes_on in ((1, "1d", True), (5, "1d", False), (60, "90d", True)):
        await db.execute(text("DELETE FROM custom_model_budget WHERE scope = 'group'"))
        await budget(db, group("vip"), "*", dollars, period)
        answer = await rules_for_gateway(db, gone, litellm)
        theirs = [b["nanos"] / DOLLAR for b in answer["budgets"] if b["user_id"] == "A"]
        assert theirs == [50] * goes_on, (dollars, period)


# ─── Setting and ending one ───────────────────────────────────


async def test_a_raise_needs_a_budget_that_is_less(portal, db):
    answer = await lift(portal, ("*", 20))
    assert (answer.status_code, answer.json()["detail"]) == (409, "There is no budget to raise for all models")
    await budget(db, EVERYONE, "*", 10)
    await budget(db, EVERYONE, "glm-5", None)
    assert (await lift(portal, ("glm-5", 5))).json()["detail"] == "There is no budget to raise for glm-5"
    for amount in (10, 9.99):
        answer = await lift(portal, ("*", amount))
        assert answer.status_code == 422
        assert answer.json()["detail"] == "The budget for all models is $10.00 already. A raise must be more."
    for wrong in (0, -1, 10**9, 20.001, None, "x"):
        assert (await lift(portal, ("*", wrong))).status_code == 422, wrong
    assert (await lift(portal)).status_code == 422
    assert (await lift(portal, ("*", 20), ("*", 30))).status_code == 422
    assert (await lift(portal, ("*", 20), path="/api/admin/limits/users/NOBODY/raise")).status_code == 404
    assert (await lift(portal, ("*", 20), ("glm-5", 5))).status_code == 409
    assert await db.scalar(text("SELECT count(*) FROM custom_personal_budget_raise")) == 0, "all or none"


async def test_a_new_raise_takes_the_place_of_the_one_before(portal, db, litellm):  # noqa: F811
    await budget(db, EVERYONE, "*", 10)
    for amount in (20, 15, 30):
        assert row(await lift(portal, ("*", amount)))["raise"]["budget"] == amount
        assert await told(db, litellm) == [(amount, "1mo")]


async def test_a_raise_can_be_ended(portal, db, litellm):  # noqa: F811
    await budget(db, EVERYONE, "*", 10)
    await budget(db, EVERYONE, "glm-5", 5)
    await lift(portal, ("*", 20), ("glm-5", 6))
    assert row(await portal.delete(RAISE, params={"model": "glm-5"}), "glm-5")["raise"] is None
    assert await told(db, litellm) == [(20, "1mo")]
    await lift(portal, ("glm-5", 6))
    answer = await portal.delete(RAISE)
    assert (answer.status_code, row(answer)["raise"], row(answer, "glm-5")["raise"]) == (200, None, None)
    assert (await portal.delete(RAISE)).status_code == 200


async def test_a_budget_for_good_ends_the_raise(portal, db, litellm):  # noqa: F811
    await budget(db, EVERYONE, "*", 10)
    await budget(db, EVERYONE, "glm-5", 5)
    await lift(portal, ("*", 20), ("glm-5", 6))
    answer = await portal.put(USER, json={"rows": [{"model": "*", "tpm": 5, "rpm": None}]})
    assert row(answer)["raise"]["budget"] == 20, "TPM and RPM have nothing to do with it"
    answer = await portal.put(USER, json={"rows": [{"model": "*", "budget": 15}]})
    assert (row(answer)["raise"], row(answer, "glm-5")["raise"]["budget"]) == (None, 6)
    assert await told(db, litellm) == [(15, "1mo")]
    answer = await portal.put(USER, json={"rows": [{"model": "glm-5", "reset": True}]})
    assert row(answer, "glm-5")["raise"] is None
    await lift(portal, ("*", 40))
    await save_rows(db, db, litellm, A, [Change(model="*", budget=30)], by="ADMIN", keeps_raise=True)
    assert await told(db, litellm) == [(40, "1mo")]


async def test_only_a_super_user_raises(portal, db):
    await budget(db, EVERYONE, "*", 10)
    for user in (person("A"), person("LEAD")):
        sign_in(user, db)
        assert (await lift(portal, ("*", 20))).status_code == 403
        assert (await portal.delete(RAISE)).status_code == 403


async def test_a_person_under_another_id_in_litellm(portal, db, litellm):  # noqa: F811
    await db.execute(text("INSERT INTO custom_users VALUES ('9001', NULL, '이영희', 'A')"))
    await budget(db, EVERYONE, "*", 10)
    assert (await lift(portal, ("*", 20), path="/api/admin/limits/users/9001/raise")).status_code == 200
    assert await told(db, litellm) == [(20, "1mo")]


# ─── Where it is seen ─────────────────────────────────────────


async def test_the_list_of_people_counts_with_the_raise(portal, db, clock):
    await budget(db, EVERYONE, "*", 10)
    assert [(c.user_id, c.share) for c in await crowded(db, db)] == [("A", 1)]
    await lift(portal, ("*", 12))
    assert [(c.user_id, c.share) for c in await crowded(db, db)] == [("A", 10 / 12)]
    shown = (await people_rows(db, db, ["A"]))["A"]
    assert (shown["spent"], shown["budget"], shown["source"]) == (10, 12, "default")
    assert shown["raised_until"] == "2027-01-01"
    assert shown["total"]["raised_until"] == "2027-01-01"
    assert shown["own"] is False, "it ends by itself"
    await lift(portal, ("*", 100))
    assert await crowded(db, db) == []
    clock.now += timedelta(days=10)
    assert (await people_rows(db, db, ["A"]))["A"]["raised_until"] is None


async def test_a_raise_of_a_budget_of_nothing(portal, db):
    """Whoever is switched off can be let in for a while, and be out of money then."""
    await budget(db, EVERYONE, "*", 0)
    assert await crowded(db, db) == []
    await lift(portal, ("*", 11))
    assert [(c.user_id, c.share) for c in await crowded(db, db)] == [("A", 10 / 11)]
    await db.execute(text("DELETE FROM custom_model_budget"))
    await budget(db, A, "*", 0)
    assert [(c.user_id, c.share) for c in await crowded(db, db)] == [("A", 10 / 11)]
    assert (await people_rows(db, db, ["A"]))["A"]["budget"] == 11


async def test_the_person_sees_it(portal, db):
    await budget(db, EVERYONE, "*", 10)
    await budget(db, EVERYONE, "glm-5", 5)
    await lift(portal, ("glm-5", 12))
    sign_in(person("A"), db)
    mine = (await portal.get("/api/me/model-budgets")).json()["subjects"][0]
    fields = ("model", "spent", "budget", "raised_until")
    assert [tuple(m[f] for f in fields) for m in mine["models"]] == [
        ("*", 10, 10, None),
        ("glm-5", 10, 12, "2027-01-01"),
    ]


async def test_the_gateways_ask_with_both_databases(gateway, db, litellm):  # noqa: F811
    app.dependency_overrides[get_litellm_client] = lambda: litellm
    sign_in(ADMIN, db)
    assert get_litellm_db in app.dependency_overrides
    assert (await gateway.get("/api/external/rate-limits")).status_code == 200

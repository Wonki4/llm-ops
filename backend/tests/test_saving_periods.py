"""The period of a budget: how a table shows it, how it is saved, and how LiteLLM is kept in step."""

from datetime import UTC, datetime, time, timedelta

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select, text

from app.api.model_rate_limits import rules_for_gateway
from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.jobs.apply_cost_schedule import schedule_tz
from app.services.budget_periods import today, window
from app.services.litellm_totals import NO_BUDGET, totals_of
from app.services.model_budgets import DOLLAR, Subject
from app.services.own_limits import list_members
from app.services.subject_limits import Change
from tests.conftest import KEY1, person, sign_in
from tests.test_litellm_totals import common, like_litellm, own, row_of
from tests.test_subject_limits import (  # noqa: F401
    EACH,
    HONG,
    KEY,
    TEAM,
    budget,
    litellm,
    raise_for_a_time,
    rows,
    save,
    spend,
)
from tests.test_total_budget_follows import end_by_hand, portal, start_raise  # noqa: F401

pytestmark = pytest.mark.filterwarnings("error")

STARTED = today() - timedelta(days=3)  # the budgets of 10 days in these tests are in their fourth
ENDS = STARTED + timedelta(days=10)


def midnight(day):
    """As LiteLLM keeps it."""
    return datetime.combine(day, time(), schedule_tz()).astimezone(UTC).replace(tzinfo=None)


def shown(period, since=None):
    return window(period, since, datetime.now(UTC)).shown()


async def stored(db, subject, model="*"):
    """Amount, period and first day of a subject's own rule."""
    found = await db.execute(
        select(Budget.nanos, Budget.period, Budget.since).filter_by(model=model, **subject._asdict())
    )
    if (rule := found.first()) is None:
        return None
    return rule.nanos and rule.nanos / DOLLAR, rule.period, rule.since


async def team_has(db, **values):
    columns = ", ".join(f"{name} = :{name}" for name in values)
    await db.execute(text(f"UPDATE \"LiteLLM_TeamTable\" SET {columns} WHERE team_id = 'team-x'"), values)


async def team_in_litellm(db):
    found = await db.execute(
        text(
            'SELECT max_budget, budget_duration, budget_reset_at FROM "LiteLLM_TeamTable" '
            "WHERE team_id = 'team-x'"
        )
    )
    return tuple(found.one())


async def budget_row(db, budget_id):
    found = await db.execute(
        text('SELECT max_budget, budget_duration, budget_reset_at FROM "LiteLLM_BudgetTable" WHERE budget_id = :id'),
        {"id": budget_id},
    )
    return tuple(found.one())


def about_now(moment):
    return abs(datetime.now(UTC).replace(tzinfo=None) - moment) < timedelta(minutes=1)


# ─── What a row says ──────────────────────────────────────────


async def test_each_row_counts_what_was_spent_in_its_own_period(db, litellm):  # noqa: F811
    await budget(db, TEAM, "glm-5", 5, period="1d")
    await budget(db, TEAM, "qwen", 20, period="10d", since=STARTED)
    for model, days_ago, dollars in (
        ("glm-5", 0, 1), ("glm-5", 2, 2), ("qwen", 0, 4), ("qwen", 2, 8), ("qwen", 5, 16),
    ):  # fmt: skip
        await spend(db, KEY1, "HONG", "team-x", dollars, model=model, days_ago=days_ago)
    found = await rows(db, litellm, TEAM)
    glm, qwen, free = found["glm-5"], found["qwen"], found["free"]
    assert (glm["spent"], glm["period"], glm["window"]) == (1, "1d", shown("1d"))
    assert (qwen["spent"], qwen["period"], qwen["window"]) == (12, "10d", shown("10d", STARTED))
    assert (free["spent"], free["period"], free["window"]) == (0, None, shown("1mo"))


async def test_a_row_says_the_period_of_what_would_apply_without_the_own_one(db, litellm):  # noqa: F811
    await budget(db, EACH, "glm-5", 9, period="7d")
    await budget(db, HONG, "glm-5", 5, period="1d")
    row = (await rows(db, litellm, HONG))["glm-5"]
    assert (row["period"], row["other_budget"], row["other_period"]) == ("1d", 9, "7d")
    row = (await rows(db, litellm, EACH))["glm-5"]
    assert (row["period"], row["other_period"], row["window"]) == ("7d", None, shown("7d"))


@pytest.mark.parametrize(
    ("duration", "resets", "period", "since"),
    [("30d", None, "1mo", None), ("1d", None, "1d", None), ("10d", ENDS, "10d", STARTED), (None, None, None, None)],
)
async def test_a_budget_only_litellm_has_shows_its_period(db, litellm, duration, resets, period, since):  # noqa: F811
    await team_has(db, max_budget=5, budget_duration=duration, budget_reset_at=resets and midnight(resets))
    await spend(db, KEY1, "HONG", "team-x", 2)
    row = (await rows(db, litellm, TEAM))["*"]
    assert (row["budget"], row["period"], row["window"]) == (5, period, shown(period or "1mo", since))
    assert (row["spent"], row["litellm"]["period"], row["litellm"]["state"]) == (2, period, "only")


async def test_a_period_only_litellm_knows_is_told_in_its_words(db, litellm):  # noqa: F811
    await team_has(db, max_budget=5, budget_duration="45m")
    row = (await rows(db, litellm, TEAM))["*"]
    assert (row["period"], row["litellm"]["period"]) == (None, "45m")


async def test_another_period_in_litellm_is_a_difference(db, litellm):  # noqa: F811
    await budget(db, TEAM, "*", 5, period="1d")
    await team_has(db, max_budget=5, budget_duration="1mo")
    assert (await rows(db, litellm, TEAM))["*"]["litellm"]["state"] == "differs"
    await team_has(db, budget_duration="24h")
    assert (await rows(db, litellm, TEAM))["*"]["litellm"]["state"] == "same"


async def test_the_list_of_members_counts_each_in_their_period(db):
    await budget(db, HONG, "*", 5, period="1d")
    await common(db, budget=50)
    await own(db, "KIM", budget=90)
    await spend(db, KEY1, "HONG", "team-x", 1)
    await spend(db, KEY1, "HONG", "team-x", 2, days_ago=2)
    items = (await list_members(db, db, "team-x", "", 1, 20))["items"]
    assert [(i["user_id"], i["budget"], i["period"], i["spent"], i["window"]) for i in items] == [
        ("HONG", 5, "1d", 1, shown("1d")),
        ("KIM", 90, "1mo", 0, shown("1mo")),
    ]


async def test_a_user_sees_each_budget_in_its_period(client, db):
    await budget(db, HONG, "*", 50, period="10d", since=STARTED)
    await budget(db, HONG, "glm-5", 5, period="1d")
    await spend(db, KEY1, "HONG", "team-x", 1)
    await spend(db, KEY1, "HONG", "team-x", 2, days_ago=2)
    await spend(db, KEY1, "HONG", "team-x", 4, model="qwen")
    sign_in(person("HONG"), db)
    [me] = (await client.get("/api/me/model-budgets", params={"team_id": "team-x"})).json()["subjects"]
    assert [(m["model"], m["spent"], m["budget"], m["period"], m["window"]) for m in me["models"]] == [
        ("*", 7, 50, "10d", shown("10d", STARTED)),
        ("glm-5", 1, 5, "1d", shown("1d")),
        ("qwen", 4, None, None, shown("1mo")),
    ]


# ─── Saving a period ──────────────────────────────────────────


async def test_a_period_is_saved_with_the_amount(db, litellm):  # noqa: F811
    await save(db, litellm, TEAM, {"model": "glm-5", "budget": 5, "period": "1d"}, {"model": "qwen", "budget": 7})
    assert (await stored(db, TEAM, "glm-5"), await stored(db, TEAM, "qwen")) == ((5, "1d", None), (7, "1mo", None))
    await save(db, litellm, TEAM, {"model": "glm-5", "budget": 6})
    assert await stored(db, TEAM, "glm-5") == (6, "1d", None)
    await save(db, litellm, TEAM, {"model": "glm-5", "budget": 6, "period": "10d"})
    assert await stored(db, TEAM, "glm-5") == (6, "10d", today())
    await save(db, litellm, TEAM, {"model": "glm-5", "budget": 6, "period": "6h"})
    assert await stored(db, TEAM, "glm-5") == (6, "6h", None)


@pytest.mark.parametrize("period", [{}, {"period": "10d"}])
async def test_another_amount_does_not_start_a_number_of_days_again(db, litellm, period):  # noqa: F811
    await budget(db, TEAM, "glm-5", 5, period="10d", since=STARTED - timedelta(days=20))
    await save(db, litellm, TEAM, {"model": "glm-5", "budget": 6, **period})
    assert await stored(db, TEAM, "glm-5") == (6, "10d", STARTED)
    # The first value of their own goes on with the period that applied until then.
    await budget(db, EACH, "glm-5", 5, period="10d", since=STARTED)
    await save(db, litellm, HONG, {"model": "glm-5", "budget": 6, **period})
    assert await stored(db, HONG, "glm-5") == (6, "10d", STARTED)
    await save(db, litellm, HONG, {"model": "glm-5", "budget": 6, "period": "20d"})
    assert await stored(db, HONG, "glm-5") == (6, "20d", today())


async def test_no_limit_has_no_period(db, litellm):  # noqa: F811
    await budget(db, Subject("team"), "glm-5", 5, period="1d")
    await save(db, litellm, TEAM, {"model": "glm-5", "budget": None})
    assert await stored(db, TEAM, "glm-5") == (None, "1mo", None)
    assert (await rows(db, litellm, TEAM))["glm-5"]["period"] is None


@pytest.mark.parametrize(
    "bad", [{"period": "1d"}, {"tpm": 1, "rpm": 1, "period": "1d"}, {"reset": True, "period": "1d"}]
    + [{"budget": 5, "period": period} for period in ("", "30d", "5h", "24h", "91d", "2mo", "7", "-1d", 7)],
)  # fmt: skip
def test_bad_periods_are_refused(bad):
    with pytest.raises(ValidationError):
        Change(model="*", **bad)


# ─── The total in LiteLLM ─────────────────────────────────────


async def test_litellm_gets_the_period_once(db, litellm):  # noqa: F811
    like_litellm(litellm, db)
    await save(db, litellm, TEAM, {"model": "*", "budget": 5, "period": "1d"})
    litellm.update_team.assert_awaited_once_with("team-x", max_budget=5.0, budget_duration="1d")
    litellm.update_team.reset_mock()
    await save(db, litellm, TEAM, {"model": "*", "budget": 6})
    litellm.update_team.assert_awaited_once_with("team-x", max_budget=6.0)
    assert await team_in_litellm(db) == (6, "1d", midnight(today() + timedelta(days=1)))
    assert (await rows(db, litellm, TEAM))["*"]["litellm"]["state"] == "same"


async def test_another_amount_keeps_litellms_date_of_a_number_of_days(db, litellm):  # noqa: F811
    """It would move with every save, and no longer be the one that is shown."""
    like_litellm(litellm, db)
    await team_has(db, max_budget=5, budget_duration="10d", budget_reset_at=midnight(ENDS), spend=3)
    await save(db, litellm, TEAM, {"model": "*", "budget": 6, "period": "10d"})
    assert await stored(db, TEAM) == (6, "10d", STARTED)
    assert await team_in_litellm(db) == (6, "10d", midnight(ENDS))


@pytest.mark.parametrize("held", ["1mo", None])
async def test_what_litellm_counted_for_longer_starts_again(db, litellm, held):  # noqa: F811
    """Otherwise the money of a month, or of all time, would use up the first day."""
    like_litellm(litellm, db)
    if today().day == 1 and held:
        pytest.skip("today is all of the month there is")
    await team_has(db, max_budget=900, budget_duration=held, spend=640)
    await save(db, litellm, TEAM, {"model": "*", "budget": 50, "period": "1d"})
    amount, duration, resets_at = await team_in_litellm(db)
    assert (amount, duration, about_now(resets_at)) == (50, "1d", True)


async def test_what_litellm_counted_for_a_shorter_time_goes_on(db, litellm):  # noqa: F811
    like_litellm(litellm, db)
    await team_has(db, max_budget=5, budget_duration="1d", spend=3)
    await save(db, litellm, TEAM, {"model": "*", "budget": 50, "period": "1mo"})
    first = window("1mo", None, datetime.now(UTC)).end.date()
    assert await team_in_litellm(db) == (50, "1mo", midnight(first))


async def test_a_key_starts_again_too(db, litellm):  # noqa: F811
    like_litellm(litellm, db)
    await db.execute(text('UPDATE "LiteLLM_VerificationToken" SET spend = 9 WHERE token = :k'), {"k": KEY1})
    await save(db, litellm, KEY, {"model": "*", "budget": 5, "period": "1h"})
    litellm.update_key.assert_awaited_once_with(KEY1, max_budget=5.0, budget_duration="1h")
    now = await totals_of(db, KEY)
    assert now.duration == "1h" and about_now(now.resets_at)


async def test_where_litellm_starts_today_so_does_the_new_budget(db, litellm):  # noqa: F811
    """A default is not in LiteLLM, which can only count a number of days from today."""
    like_litellm(litellm, db)
    await budget(db, Subject("team"), "*", 5, period="10d", since=STARTED)
    await budget(db, Subject("team"), "glm-5", 5, period="10d", since=STARTED)
    await save(db, litellm, TEAM, {"model": "*", "budget": 6}, {"model": "glm-5", "budget": 6})
    assert (await stored(db, TEAM), await stored(db, TEAM, "glm-5")) == ((6, "10d", today()), (6, "10d", STARTED))
    assert (await team_in_litellm(db))[2] == midnight(today() + timedelta(days=10))


@pytest.mark.parametrize("late", [-1, 1])
async def test_a_date_that_moved_in_litellm_is_put_right(db, litellm, late):  # noqa: F811
    """It counts from the day it started again, which is another one when it was away over midnight."""
    like_litellm(litellm, db)
    await budget(db, TEAM, "*", 5, period="10d", since=STARTED)
    await team_has(db, max_budget=5, budget_duration="10d", budget_reset_at=midnight(ENDS + timedelta(days=late)))
    await save(db, litellm, TEAM, {"model": "*", "budget": 6})
    assert await stored(db, TEAM) == (6, "10d", STARTED)
    assert await team_in_litellm(db) == (6, "10d", midnight(ENDS))


@pytest.mark.parametrize("period", ["1h", "1mo"])
async def test_what_litellm_was_about_to_start_again_it_still_does(db, litellm, period):  # noqa: F811
    """For some minutes after a period has ended LiteLLM holds what was spent in it."""
    like_litellm(litellm, db)
    await team_has(db, max_budget=5, budget_duration="1d", budget_reset_at=midnight(today()), spend=5)
    await save(db, litellm, TEAM, {"model": "*", "budget": 6, "period": period})
    amount, duration, resets_at = await team_in_litellm(db)
    assert (amount, duration, about_now(resets_at)) == (6, period, True)


async def test_the_screen_knows_for_which_periods_litellm_starts_again(db, litellm):  # noqa: F811
    async def restarts(subject=TEAM):
        return set((await rows(db, litellm, subject))["*"]["litellm"]["restarts"])

    fixed = {"1mo", "7d", "1d", "1h", "2h", "3h", "4h", "6h", "8h", "12h"}
    now = datetime.now(UTC)
    later = {p for p in fixed if window(p, None, now).start > window("7d", None, now).start}
    await team_has(db, max_budget=5, budget_duration="7d", spend=3)
    assert await restarts() == later
    await team_has(db, budget_duration=None)
    assert await restarts() == fixed, "it has counted since ever"
    await team_has(db, budget_duration="7d", budget_reset_at=midnight(today()))
    assert await restarts() == fixed, "it is about to start again"
    await team_has(db, spend=0)
    assert await restarts() == set()


async def test_the_screen_knows_whether_the_common_period_starts_a_member_again(db, litellm):  # noqa: F811
    await common(db, budget=5, duration="10d", resets_at=midnight(ENDS))
    await own(db, budget=80, spend=30)
    for theirs, again in (("1d", False), (None, True)):
        await db.execute(
            text("UPDATE \"LiteLLM_BudgetTable\" SET budget_duration = :d WHERE budget_id = 'own-HONG'"), {"d": theirs}
        )
        assert ("10d" in (await rows(db, litellm, HONG))["*"]["litellm"]["restarts"]) is again


# ─── Members in LiteLLM ───────────────────────────────────────


@pytest.mark.parametrize("change", [{"budget": 9}, {"tpm": 5, "rpm": 5}, {"budget": 9, "period": "10d"}])
async def test_a_first_own_value_keeps_the_date_of_the_team(db, litellm, change):  # noqa: F811
    like_litellm(litellm, db)
    await common(db, budget=5, duration="10d", resets_at=midnight(ENDS))
    await budget(db, EACH, "*", 5, period="10d", since=STARTED)
    await save(db, litellm, HONG, {"model": "*", **change})
    assert await row_of(db) == "copy-HONG"
    assert (await budget_row(db, "copy-HONG"))[1:] == ("10d", midnight(ENDS))
    assert (await budget_row(db, "common"))[2] == midnight(ENDS)


async def test_no_limit_of_a_member_needs_no_date(db, litellm):  # noqa: F811
    like_litellm(litellm, db)
    await common(db, budget=5)
    await save(db, litellm, HONG, {"model": "*", "budget": None})
    assert (await budget_row(db, "copy-HONG"))[0] == NO_BUDGET


async def test_only_the_member_starts_again(db, litellm):  # noqa: F811
    like_litellm(litellm, db)
    await common(db, budget=50, duration=None)
    await db.execute(text('UPDATE "LiteLLM_TeamMembership" SET spend = 30'))
    await save(db, litellm, HONG, {"model": "*", "budget": 5, "period": "1d"})
    amount, duration, resets_at = await budget_row(db, "copy-HONG")
    assert (amount, duration, about_now(resets_at)) == (5, "1d", True)
    assert await budget_row(db, "common") == (50, None, None)


async def test_the_period_of_the_team_reaches_those_who_follow_its_budget(db, litellm):  # noqa: F811
    """A member with only TPM and RPM of their own has a row of their own, which LiteLLM resets by itself."""
    like_litellm(litellm, db)
    await common(db, budget=50)
    await budget(db, EACH, "*", 50)
    await own(db, "HONG", tpm=5, rpm=5)
    await own(db, "KIM", budget=80)
    await save(db, litellm, EACH, {"model": "*", "budget": 5, "period": "10d"})
    at = (await budget_row(db, "common"))[2]
    assert await budget_row(db, "own-HONG") == (None, "10d", at)
    assert (await budget_row(db, "own-KIM"))[:2] == (80, "1mo")


async def test_and_those_whose_budget_is_only_raised(portal, db, litellm):  # noqa: F811
    like_litellm(litellm, db)
    await common(db, budget=50)
    await budget(db, EACH, "*", 50)
    await start_raise(portal)
    await db.execute(text("UPDATE custom_member_budget_boost SET created_at = now() - interval '1 hour'"))
    await save(db, litellm, EACH, {"model": "*", "budget": 5, "period": "1d"})
    assert (await budget_row(db, "copy-HONG"))[:2] == (200, "1d")
    await end_by_hand(portal)
    assert await row_of(db) == "common"


async def test_members_keep_their_budget_with_its_period(db, litellm):  # noqa: F811
    await own(db, "HONG", budget=9, duration="10d", resets_at=midnight(ENDS))
    await own(db, "KIM", budget=8, duration=None)
    await save(db, litellm, EACH, {"model": "*", "budget": 5, "period": "1d"})
    assert await stored(db, HONG) == (9, "10d", STARTED)
    assert await stored(db, Subject("team_user", "team-x", "KIM")) == (8, "1mo", None)


@pytest.mark.parametrize(("theirs", "teams", "again"), [("1mo", "1h", True), ("1h", "1mo", False), (None, "1d", True)])
async def test_back_on_a_shorter_period_a_member_starts_again(db, litellm, theirs, teams, again):  # noqa: F811
    """Only this member. The row of the team is everybody's."""
    if theirs == "1mo" and shown("1mo")["start"] == shown("1h")["start"][:10] and datetime.now(schedule_tz()).hour == 0:
        pytest.skip("this hour is all of the month there is")
    like_litellm(litellm, db)
    await common(db, budget=5, duration=teams)
    await own(db, budget=80, spend=30, duration=theirs)
    before = await budget_row(db, "common")
    await save(db, litellm, HONG, {"model": "*", "reset": True})
    assert (await row_of(db), await budget_row(db, "common")) == ("common", before)
    assert litellm.reset_member_spend.await_args_list == ([(("team-x", "HONG"),)] if again else [])


async def test_an_older_litellm_cannot_do_that(db, litellm):  # noqa: F811
    like_litellm(litellm, db)
    await common(db, budget=5, duration="1h")
    await own(db, budget=80, spend=30)
    litellm.reset_member_spend.side_effect = httpx.ConnectError("no such route")
    await save(db, litellm, HONG, {"model": "*", "reset": True})
    assert await row_of(db) == "common"


# ─── A raise ──────────────────────────────────────────────────


async def test_a_raise_and_its_end_keep_period_and_date(portal, db, litellm):  # noqa: F811
    like_litellm(litellm, db)
    await common(db, budget=5, duration="10d", resets_at=midnight(ENDS))
    await budget(db, EACH, "*", 5, period="10d", since=STARTED)
    await save(db, litellm, HONG, {"model": "*", "tpm": 7, "rpm": 7})
    await start_raise(portal, 9)
    assert await budget_row(db, "copy-HONG") == (9, "10d", midnight(ENDS))
    await end_by_hand(portal)
    assert await budget_row(db, "copy-HONG") == (None, "10d", midnight(ENDS))


async def test_a_raise_of_someone_who_follows_the_team(portal, db, litellm):  # noqa: F811
    like_litellm(litellm, db)
    await common(db, budget=5, duration="10d", resets_at=midnight(ENDS))
    await start_raise(portal, 9)
    assert await budget_row(db, "copy-HONG") == (9, "10d", midnight(ENDS))


async def test_a_raise_right_after_a_period_ended_does_not_keep_what_was_spent_in_it(portal, db, litellm):  # noqa: F811
    like_litellm(litellm, db)
    await common(db, budget=50, resets_at=midnight(today()))
    await db.execute(text('UPDATE "LiteLLM_TeamMembership" SET spend = 50'))
    await start_raise(portal, 80)
    amount, duration, resets_at = await budget_row(db, "copy-HONG")
    assert (amount, duration, about_now(resets_at)) == (80, "1mo", True)


async def test_the_end_of_a_raise_brings_back_a_daily_budget(portal, db, litellm):  # noqa: F811
    like_litellm(litellm, db)
    await save(db, litellm, HONG, {"model": "*", "budget": 5, "period": "1d"})
    await start_raise(portal, 9)
    told = (await rules_for_gateway(db, db, litellm))["budgets"]
    assert [(b["nanos"] / DOLLAR, b["cycle"]) for b in told] == [(9, "1d")]
    await end_by_hand(portal)
    assert (await budget_row(db, "copy-HONG"))[:2] == (5, "1d")


# ─── Budgets other screens change in LiteLLM ──────────────────


async def test_the_budget_of_a_member_keeps_its_period(portal, db, litellm):  # noqa: F811
    like_litellm(litellm, db)
    await common(db, budget=5, duration="10d", resets_at=midnight(ENDS))
    await budget(db, EACH, "*", 5, period="10d", since=STARTED)
    path = "/api/teams/team-x/members/HONG/budget"
    for amount in (7, 8):
        assert (await portal.put(path, json={"max_budget": amount})).status_code == 200
        assert await stored(db, HONG) == (amount, "10d", STARTED)
        assert await budget_row(db, "copy-HONG") == (amount, "10d", midnight(ENDS))


async def test_a_member_only_litellm_knows_keeps_the_date_of_the_team(portal, db, litellm):  # noqa: F811
    like_litellm(litellm, db)
    await common(db, budget=5, duration="10d", resets_at=midnight(ENDS))
    path = "/api/teams/team-x/members/HONG/budget"
    assert (await portal.put(path, json={"max_budget": 7})).status_code == 200
    assert await budget_row(db, "copy-HONG") == (7, "10d", midnight(ENDS))


async def test_the_external_api_can_change_the_period(portal, db, litellm):  # noqa: F811
    like_litellm(litellm, db)
    await budget(db, TEAM, "*", 30)
    path = "/api/external/teams/team-x/budget"

    async def put(**body):
        assert (await portal.put(path, json=body)).status_code == 200
        return await stored(db, TEAM)

    assert await put(max_budget=5, budget_duration="1d") == (5, "1d", None)
    assert await put(max_budget=6) == (6, "1d", None)
    assert await put(budget_duration="7d") == (6, "7d", None)
    assert await put(max_budget=7, budget_duration="10d") == (7, "10d", today())
    await db.execute(text("UPDATE custom_model_budget SET since = :day"), {"day": STARTED})
    await team_has(db, budget_reset_at=midnight(ENDS))
    # A script may send the same every night. The ten days go on.
    assert await put(max_budget=8, budget_duration="10d") == (8, "10d", STARTED)
    assert await team_in_litellm(db) == (8, "10d", midnight(ENDS))
    assert await put(budget_duration=None) == (8, "10d", STARTED)


async def test_the_external_api_starts_litellm_again_too(portal, db, litellm):  # noqa: F811
    like_litellm(litellm, db)
    await budget(db, TEAM, "*", 30)
    await team_has(db, max_budget=30, spend=25)
    body = {"max_budget": 5, "budget_duration": "1d"}
    assert (await portal.put("/api/external/teams/team-x/budget", json=body)).status_code == 200
    assert about_now((await team_in_litellm(db))[2])


async def test_a_script_that_sends_the_period_every_night_does_not_keep_litellm_from_starting_again(
    portal, db, litellm  # noqa: F811
):
    like_litellm(litellm, db)
    await budget(db, TEAM, "*", 5, period="1d")
    await team_has(db, max_budget=5, budget_duration="1d", budget_reset_at=midnight(today()), spend=5)
    body = {"max_budget": 5, "budget_duration": "1d"}
    assert (await portal.put("/api/external/teams/team-x/budget", json=body)).status_code == 200
    assert about_now((await team_in_litellm(db))[2])


async def test_a_team_made_by_a_script_starts_its_days_with_litellm(portal, db, litellm):  # noqa: F811
    await budget(db, Subject("team"), "*", 5, period="10d", since=STARTED)
    litellm.create_team.return_value = {"team_id": "new"}
    body = {"max_budget": 9, "budget_duration": "10d", "create_if_missing": True}
    assert (await portal.put("/api/external/teams/by-name/New/budget", json=body)).status_code == 200
    assert await stored(db, Subject("team", "new")) == (9, "10d", today())


async def test_a_duration_alone_makes_no_budget(portal, db):  # noqa: F811
    await budget(db, Subject("team"), "*", 30)
    assert (await portal.put("/api/external/teams/team-x/budget", json={"budget_duration": "1d"})).status_code == 200
    assert await stored(db, TEAM) is None


async def test_raises_are_told_with_the_period_litellm_has(db, litellm):  # noqa: F811
    """What the member list and the budget request show as the amount that applies."""
    from app.services.member_budget_boost import applied_budgets

    async def applied():
        return {who: tuple(b[:2]) for who, b in (await applied_budgets(db, db, "team-x", ["HONG", "KIM"])).items()}

    assert await applied() == {"HONG": (None, None), "KIM": (None, None)}
    await budget(db, Subject("team_user"), "*", 5, period="1d")
    assert await applied() == {"HONG": (5, "1d"), "KIM": (5, "1d")}
    await raise_for_a_time(db, 9)
    assert await applied() == {"HONG": (9, "1d"), "KIM": (5, "1d")}
    await common(db, budget=50)
    await own(db, budget=8, duration="1w")
    assert await applied() == {"HONG": (8, "7d"), "KIM": (50, "1mo")}

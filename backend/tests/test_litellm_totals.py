"""LiteLLM's own budget, TPM and RPM of a subject: reading them, and saving a total there too."""

from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text

from app.services.litellm_totals import NO_BUDGET, NO_RATE, limit_or_none, totals_of, write_totals
from app.services.model_budgets import Subject
from tests.conftest import KEY1, KEY2

TEAM = Subject("team", "team-x")
EACH = Subject("team_user", "team-x")
HONG = Subject("team_user", "team-x", "HONG")
PERSON = Subject("user", user_id="HONG")
KEY = Subject("key", key_hash=KEY1)


async def common(db, budget=50.0, tpm=1000, rpm=10):
    """The value LiteLLM applies to each member of team-x. HONG and KIM point at it."""
    await db.execute(
        text('INSERT INTO "LiteLLM_BudgetTable"(budget_id, max_budget, tpm_limit, rpm_limit) VALUES (:id, :b, :t, :r)'),
        {"id": "common", "b": budget, "t": tpm, "r": rpm},
    )
    await db.execute(
        text(
            """UPDATE "LiteLLM_TeamTable" SET metadata = metadata || '{"team_member_budget_id": "common"}'
               WHERE team_id = 'team-x'"""
        )
    )
    await db.execute(text("""UPDATE "LiteLLM_TeamMembership" SET budget_id = 'common' WHERE team_id = 'team-x'"""))


async def own(db, user_id="HONG", budget=None, tpm=None, rpm=None, spend=0.0):
    await db.execute(
        text('INSERT INTO "LiteLLM_BudgetTable"(budget_id, max_budget, tpm_limit, rpm_limit) VALUES (:id, :b, :t, :r)'),
        {"id": f"own-{user_id}", "b": budget, "t": tpm, "r": rpm},
    )
    await db.execute(
        text(
            'UPDATE "LiteLLM_TeamMembership" SET budget_id = :id, spend = :s '
            "WHERE team_id = 'team-x' AND user_id = :u"
        ),
        {"id": f"own-{user_id}", "s": spend, "u": user_id},
    )


@pytest.fixture
def litellm():
    return AsyncMock()


async def write(litellm, db, subject, **changes):
    await write_totals(litellm, db, subject, await totals_of(db, subject), **changes)


# ─── Reading ──────────────────────────────────────────────────


async def test_the_values_of_a_team_and_a_key(db):
    await db.execute(
        text(
            """UPDATE "LiteLLM_TeamTable" SET max_budget = 1000, spend = 640, tpm_limit = 5, models = '{glm-5}'
               WHERE team_id = 'team-x'"""
        )
    )
    await db.execute(
        text('UPDATE "LiteLLM_VerificationToken" SET max_budget = 7, rpm_limit = 3 WHERE token = :k'), {"k": KEY1}
    )
    team, key = await totals_of(db, TEAM), await totals_of(db, KEY)
    assert (team.name, team.models, team.budget, team.spent, team.tpm, team.rpm) == ("X", ["glm-5"], 1000, 640, 5, None)
    assert (team.model_tpm, team.model_rpm) == ({}, {"org/A": 700})
    assert (key.name, key.owner, key.team_id, key.budget, key.rpm) == ("hong-1", "HONG", "team-x", 7, 3)
    assert (key.model_tpm, key.model_rpm) == ({"org/A": 5000}, {})


async def test_a_member_follows_the_common_value_until_they_have_their_own(db):
    await common(db)
    each, hong = await totals_of(db, EACH), await totals_of(db, HONG)
    assert (each.budget, each.tpm, each.rpm, each.spent) == (50, 1000, 10, None)
    assert (hong.own, hong.budget, hong.tpm, hong.common.budget, hong.common.tpm) == (False, None, None, 50, 1000)
    await own(db, budget=80, tpm=2000, spend=12.5)
    hong = await totals_of(db, HONG)
    assert (hong.own, hong.budget, hong.tpm, hong.rpm, hong.spent) == (True, 80, 2000, None, 12.5)


async def test_a_huge_value_is_no_limit(db):
    await common(db)
    await own(db, budget=NO_BUDGET, tpm=NO_RATE, rpm=NO_RATE)
    hong = await totals_of(db, HONG)
    assert (hong.own, hong.budget, hong.tpm, hong.rpm, hong.unlimited) == (True, None, None, None, True)
    assert limit_or_none(None, NO_BUDGET) is None
    assert limit_or_none(5, NO_BUDGET) == 5


async def test_someone_without_a_litellm_row_yet_and_what_does_not_exist(db):
    person = await totals_of(db, PERSON)
    assert (person.name, person.models, person.budget, person.tpm) == ("HONG", [], None, None)
    assert await totals_of(db, Subject("team", "nowhere")) is None
    assert await totals_of(db, Subject("team_user", "nowhere")) is None
    assert await totals_of(db, Subject("team_user", "team-x", "PARK")) is None
    assert await totals_of(db, Subject("key", key_hash="9" * 64)) is None


async def test_a_member_is_known_by_any_of_litellms_lists(db):
    await db.execute(text("""UPDATE "LiteLLM_TeamTable" SET members = '{PARK}', admins = '{LEE}'"""))
    for user_id in ("PARK", "LEE"):
        found = await totals_of(db, Subject("team_user", "team-x", user_id))
        assert (found.own, found.spent) == (False, 0)


# ─── Saving ───────────────────────────────────────────────────


async def test_a_team(db, litellm):
    await write(litellm, db, TEAM, budget=500.0)
    litellm.update_team.assert_awaited_once_with("team-x", max_budget=500.0, budget_duration="1mo")
    litellm.update_team.reset_mock()
    await write(litellm, db, TEAM, budget=None, rate=(None, 60))
    litellm.update_team.assert_awaited_once_with("team-x", max_budget=None, tpm_limit=None, rpm_limit=60)


async def test_each_member(db, litellm):
    await write(litellm, db, EACH, budget=50.0, rate=(1000, 10))
    litellm.update_team.assert_awaited_once_with(
        "team-x",
        team_member_budget=50.0,
        team_member_budget_duration="1mo",
        team_member_tpm_limit=1000,
        team_member_rpm_limit=10,
    )


async def test_one_member(db, litellm):
    await common(db)
    await write(litellm, db, HONG, budget=80.0)
    litellm.patch_team_member.assert_awaited_once_with(
        "team-x", "HONG", max_budget_in_team=80.0, budget_duration="1mo"
    )


async def test_no_limit_for_one_member_beats_the_common_value(db, litellm):
    await common(db)
    await write(litellm, db, HONG, budget=None, rate=(None, 5))
    litellm.patch_team_member.assert_awaited_once_with(
        "team-x", "HONG", max_budget_in_team=NO_BUDGET, budget_duration="1mo", tpm_limit=NO_RATE, rpm_limit=5
    )


async def test_no_limit_for_one_member_needs_no_number_without_a_common_value(db, litellm):
    await write(litellm, db, HONG, budget=None, rate=(None, 5))
    litellm.patch_team_member.assert_awaited_once_with(
        "team-x", "HONG", max_budget_in_team=None, tpm_limit=None, rpm_limit=5
    )


async def test_a_member_with_only_their_own_rate_still_follows_the_common_budget(db, litellm):
    await common(db)
    await write(litellm, db, HONG, rate=(5, 5))
    litellm.patch_team_member.assert_awaited_once_with(
        "team-x", "HONG", max_budget_in_team=None, tpm_limit=5, rpm_limit=5
    )
    # An own budget that is there already stays.
    await own(db, budget=80)
    litellm.patch_team_member.reset_mock()
    await write(litellm, db, HONG, rate=(6, 6))
    litellm.patch_team_member.assert_awaited_once_with("team-x", "HONG", tpm_limit=6, rpm_limit=6)


async def test_a_member_back_on_the_common_value(db, litellm):
    await common(db)
    await own(db, budget=80, tpm=1)
    await write(litellm, db, HONG, reset=True)
    litellm.patch_team_member.assert_awaited_once_with(
        "team-x", "HONG", max_budget_in_team=None, budget_duration=None, tpm_limit=None, rpm_limit=None
    )
    # LiteLLM leaves such a member without any TPM and RPM unless the row points at the common value.
    found = await db.scalar(text("""SELECT budget_id FROM "LiteLLM_TeamMembership" WHERE user_id = 'HONG'
                                    AND team_id = 'team-x'"""))
    assert found == "common"


async def test_a_key(db, litellm):
    await write(litellm, db, KEY, budget=5.0)
    litellm.update_key.assert_awaited_once_with(KEY1, max_budget=5.0, budget_duration="1mo")
    litellm.update_key.reset_mock()
    await write(litellm, db, Subject("key", key_hash=KEY2), reset=True)
    litellm.update_key.assert_awaited_once_with(KEY2, max_budget=None, tpm_limit=None, rpm_limit=None)


async def test_a_person_has_only_their_rate_there(db, litellm):
    await db.execute(text("""INSERT INTO "LiteLLM_UserTable"(user_id, tpm_limit, rpm_limit) VALUES ('HONG', 9, 9)"""))
    await write(litellm, db, PERSON, budget=5.0)
    assert not litellm.mock_calls
    await write(litellm, db, PERSON, budget=5.0, rate=(None, 7))
    # LiteLLM leaves out what is null, so that is cleared in its table.
    litellm.update_user.assert_awaited_once_with("HONG", rpm_limit=7)
    assert (await db.execute(text('SELECT tpm_limit, rpm_limit FROM "LiteLLM_UserTable"'))).one() == (None, 9)


async def test_a_person_litellm_does_not_know_yet(db, litellm):
    await write(litellm, db, PERSON, rate=(5, None), email="hong@example.com")
    # Without models a new row could use every one of them.
    litellm.create_user.assert_awaited_once_with(
        "HONG", "hong@example.com", models=["no-default-models"], tpm_limit=5
    )


async def test_nothing_to_save_calls_nobody(db, litellm):
    for subject in (TEAM, EACH, HONG, KEY, PERSON):
        await write(litellm, db, subject)
    assert not litellm.mock_calls

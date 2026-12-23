"""LiteLLM's own budget, TPM and RPM of a subject: reading them, and saving a total there too."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, call

import httpx
import pytest
from sqlalchemy import text

from app.services.budget_periods import known_period, window
from app.services.litellm_totals import NO_BUDGET, NO_RATE, limit_or_none, members_totals, totals_of, write_totals
from app.services.model_budgets import Subject
from tests.conftest import KEY1, KEY2

TEAM = Subject("team", "team-x")
EACH = Subject("team_user", "team-x")
HONG = Subject("team_user", "team-x", "HONG")
PERSON = Subject("user", user_id="HONG")
KEY = Subject("key", key_hash=KEY1)


def next_reset(duration):
    """The date LiteLLM sets every time it is given a duration, in UTC as it keeps it."""
    if duration is None:
        return None
    return window(known_period(duration), None, datetime.now(UTC)).end.astimezone(UTC).replace(tzinfo=None)


async def _budget_row(db, budget_id, budget, tpm, rpm, duration, resets_at=None):
    await db.execute(
        text(
            'INSERT INTO "LiteLLM_BudgetTable"(budget_id, max_budget, tpm_limit, rpm_limit, budget_duration, '
            "budget_reset_at) VALUES (:id, :b, :t, :r, :d, :at)"
        ),
        {"id": budget_id, "b": budget, "t": tpm, "r": rpm, "d": duration, "at": resets_at or next_reset(duration)},
    )


async def common(db, budget=50.0, tpm=1000, rpm=10, duration="1mo", resets_at=None):
    """The value LiteLLM applies to each member of team-x. HONG and KIM point at it."""
    await _budget_row(db, "common", budget, tpm, rpm, duration, resets_at)
    await db.execute(
        text(
            """UPDATE "LiteLLM_TeamTable" SET metadata = metadata || '{"team_member_budget_id": "common"}'
               WHERE team_id = 'team-x'"""
        )
    )
    await db.execute(text("""UPDATE "LiteLLM_TeamMembership" SET budget_id = 'common' WHERE team_id = 'team-x'"""))


async def own(db, user_id="HONG", budget=None, tpm=None, rpm=None, spend=0.0, duration="1mo", resets_at=None):
    await _budget_row(db, f"own-{user_id}", budget, tpm, rpm, duration, resets_at)
    await db.execute(
        text(
            'UPDATE "LiteLLM_TeamMembership" SET budget_id = :id, spend = :s '
            "WHERE team_id = 'team-x' AND user_id = :u"
        ),
        {"id": f"own-{user_id}", "s": spend, "u": user_id},
    )


_OF_MEMBER = {"max_budget_in_team": "max_budget"}
_OF_EACH = {
    "team_member_budget": "max_budget",
    "team_member_budget_duration": "budget_duration",
    "team_member_tpm_limit": "tpm_limit",
    "team_member_rpm_limit": "rpm_limit",
}
_COLUMNS = ("max_budget", "tpm_limit", "rpm_limit", "budget_duration", "budget_reset_at")
_OF_THEMSELVES = ("max_budget", "tpm_limit", "rpm_limit", "budget_duration")


def like_litellm(client, db):
    """Make ``client`` change teams, their members and keys the way LiteLLM 1.102.0 does."""

    async def member_update(team_id, user_id, **sent):
        who = {"team": team_id, "user": user_id}
        member = "WHERE team_id = :team AND user_id = :user"
        now = await db.scalar(text(f'SELECT budget_id FROM "LiteLLM_TeamMembership" {member}'), who)
        base = {}
        if now:
            found = await db.execute(
                text(f'SELECT {", ".join(_COLUMNS)} FROM "LiteLLM_BudgetTable" WHERE budget_id = :id'), {"id": now}
            )
            base = dict(found.mappings().one())
        merged = dict.fromkeys(_COLUMNS) | base | {_OF_MEMBER.get(name, name): value for name, value in sent.items()}
        if "budget_duration" in sent or not now or now == "common":
            merged["budget_reset_at"] = next_reset(merged["budget_duration"])
        if not any(value is not None for value in merged.values()):
            # Nothing is left to apply: the member gives the row up, and gets no other.
            await db.execute(text(f'UPDATE "LiteLLM_TeamMembership" SET budget_id = NULL {member}'), who)
        elif now and now != "common":
            values = ", ".join(f"{name} = :{name}" for name in _COLUMNS)
            await db.execute(
                text(f'UPDATE "LiteLLM_BudgetTable" SET {values} WHERE budget_id = :id'), merged | {"id": now}
            )
        else:
            # The row of the team is shared, so the member gets a copy.
            copy = f"copy-{user_id}"
            await db.execute(text('DELETE FROM "LiteLLM_BudgetTable" WHERE budget_id = :id'), {"id": copy})
            await db.execute(
                text(
                    f'INSERT INTO "LiteLLM_BudgetTable"(budget_id, {", ".join(_COLUMNS)}) '
                    f"VALUES (:id, {', '.join(f':{name}' for name in _COLUMNS)})"
                ),
                merged | {"id": copy},
            )
            await db.execute(
                text(f'UPDATE "LiteLLM_TeamMembership" SET budget_id = :id {member}'), who | {"id": copy}
            )

    async def leaving_out_null(team_id, user_id, **sent):
        await member_update(team_id, user_id, **{name: value for name, value in sent.items() if value is not None})

    async def write(table, where, who, values):
        if "budget_duration" in values:
            values["budget_reset_at"] = next_reset(values["budget_duration"])
        if values:
            columns = ", ".join(f"{name} = :{name}" for name in values)
            await db.execute(text(f'UPDATE "{table}" SET {columns} WHERE {where} = :who'), values | {"who": who})

    async def team_update(team_id, **sent):
        each = {column: sent[name] for name, column in _OF_EACH.items() if name in sent}
        await write("LiteLLM_BudgetTable", "budget_id", "common", each)
        await write("LiteLLM_TeamTable", "team_id", team_id, {n: sent[n] for n in _OF_THEMSELVES if n in sent})

    async def key_update(key, **sent):
        await write("LiteLLM_VerificationToken", "token", key, {n: sent[n] for n in _OF_THEMSELVES if n in sent})

    async def user_new(user_id, email, **sent):
        new = {"id": user_id, "m": sent.pop("models")}
        await db.execute(text('INSERT INTO "LiteLLM_UserTable"(user_id, models) VALUES (:id, :m)'), new)
        await write("LiteLLM_UserTable", "user_id", user_id, sent)

    async def user_update(user_id, **sent):
        await write("LiteLLM_UserTable", "user_id", user_id, {n: v for n, v in sent.items() if v is not None})

    client.create_user.side_effect = user_new
    client.update_user.side_effect = user_update
    client.patch_team_member.side_effect = member_update
    client.update_team_member.side_effect = leaving_out_null
    client.update_team.side_effect = team_update
    client.update_key.side_effect = key_update


async def row_of(db, user_id="HONG"):
    """The row LiteLLM applies to a member of team-x."""
    return await db.scalar(
        text("SELECT budget_id FROM \"LiteLLM_TeamMembership\" WHERE team_id = 'team-x' AND user_id = :u"),
        {"u": user_id},
    )


@pytest.fixture
def litellm():
    return AsyncMock()


async def write(litellm, db, subject, period="1mo", **changes):
    of_time = window(period, None, datetime.now(UTC))
    await write_totals(litellm, db, subject, await totals_of(db, subject), window=of_time, **changes)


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


async def test_members_without_a_rate_of_their_own_get_the_new_common_one(db, litellm):
    """LiteLLM gives a member with an own budget a copy of the common rate, which would stay the old one."""
    await common(db, tpm=1000, rpm=10)
    await own(db, "HONG", budget=80, tpm=1000, rpm=10)
    await own(db, "KIM", tpm=5, rpm=10)

    async def rates():
        found = await members_totals(db, "team-x", ["HONG", "KIM"])
        return {user_id: now.rate for user_id, now in found.items()}

    like_litellm(litellm, db)
    await write(litellm, db, EACH, rate=(2000, None))
    assert await rates() == {"HONG": (2000, None), "KIM": (5, 10)}
    await write(litellm, db, EACH, rate=(3000, None), own_rates=["HONG"])
    assert await rates() == {"HONG": (2000, None), "KIM": (5, 10)}


async def test_a_row_that_members_share_stays_as_it_is(db, litellm):
    """Older versions gave several people one row. What changes for one team must not change for another."""
    await common(db, tpm=1000, rpm=10)
    await own(db, "HONG", budget=80, tpm=1000, rpm=10)
    await db.execute(
        text(
            """INSERT INTO "LiteLLM_TeamMembership"(user_id, team_id, budget_id)
               VALUES ('LEE', 'team-y', 'own-HONG')"""
        )
    )
    like_litellm(litellm, db)
    await write(litellm, db, EACH, rate=(2000, None))
    assert (await totals_of(db, HONG)).rate == (1000, 10)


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
        "team-x", "HONG", max_budget_in_team=NO_BUDGET, tpm_limit=NO_RATE, rpm_limit=5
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
        "team-x", "HONG", max_budget_in_team=None, budget_duration="1mo", tpm_limit=5, rpm_limit=5
    )
    # An own budget that is there already stays.
    await own(db, budget=80)
    litellm.patch_team_member.reset_mock()
    await write(litellm, db, HONG, rate=(6, 6))
    litellm.patch_team_member.assert_awaited_once_with("team-x", "HONG", tpm_limit=6, rpm_limit=6)


async def test_a_member_back_on_the_common_value(db, litellm):
    await common(db)
    await own(db, budget=80, tpm=1)
    like_litellm(litellm, db)
    await write(litellm, db, HONG, reset=True)
    # The common TPM and RPM, because LiteLLM reads an empty one as no limit.
    litellm.patch_team_member.assert_awaited_once_with(
        "team-x", "HONG", max_budget_in_team=None, budget_duration="1mo", tpm_limit=1000, rpm_limit=10
    )
    assert await row_of(db) == "common"


async def test_a_member_keeps_the_limits_the_portal_does_not_know(db, litellm):
    """Their row may say which models they may call. It stays, with the common TPM and RPM."""
    await common(db)
    await own(db, budget=80, tpm=1)
    await db.execute(
        text("UPDATE \"LiteLLM_BudgetTable\" SET allowed_models = '{glm-5}' WHERE budget_id = 'own-HONG'")
    )
    like_litellm(litellm, db)
    await write(litellm, db, HONG, reset=True)
    now = await totals_of(db, HONG)
    assert (await row_of(db), now.budget, now.tpm, now.rpm) == ("own-HONG", None, 1000, 10)


async def test_back_on_the_common_value_where_that_has_no_tpm_and_rpm(db, litellm):
    await common(db, tpm=None, rpm=None)
    await own(db, budget=80, tpm=1)
    like_litellm(litellm, db)
    await write(litellm, db, HONG, reset=True)
    assert await row_of(db) == "common"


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
    # The second call makes it read the row again.
    assert litellm.update_user.await_args_list == [call("HONG", rpm_limit=7), call("HONG", rpm_limit=7)]
    assert (await db.execute(text('SELECT tpm_limit, rpm_limit FROM "LiteLLM_UserTable"'))).one() == (None, 9)


async def test_a_persons_rate_stays_when_litellm_does_not_answer(db, litellm):
    await db.execute(text("""INSERT INTO "LiteLLM_UserTable"(user_id, tpm_limit, rpm_limit) VALUES ('HONG', 9, 9)"""))
    await db.commit()
    litellm.update_user.side_effect = httpx.ConnectError("down")
    with pytest.raises(httpx.ConnectError):
        await write(litellm, db, PERSON, rate=(None, 7))
    await db.rollback()
    assert (await db.execute(text('SELECT tpm_limit, rpm_limit FROM "LiteLLM_UserTable"'))).one() == (9, 9)


async def test_a_persons_rate_is_saved_once_it_is_cleared(db, litellm):
    """LiteLLM reads the row again by itself after a while, so this is no reason to say that nothing changed."""
    await db.execute(text("""INSERT INTO "LiteLLM_UserTable"(user_id, tpm_limit, rpm_limit) VALUES ('HONG', 9, 9)"""))
    litellm.update_user.side_effect = [{}, httpx.ConnectError("down")]
    await write(litellm, db, PERSON, rate=(None, None))
    assert (await db.execute(text('SELECT tpm_limit, rpm_limit FROM "LiteLLM_UserTable"'))).one() == (None, None)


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

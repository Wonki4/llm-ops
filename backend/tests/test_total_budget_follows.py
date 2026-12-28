"""Other places that change a budget in LiteLLM keep the new total budget the same, where one applies."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.api.model_rate_limits import rules_for_gateway
from app.clients.litellm import get_litellm_client
from app.config import settings
from app.db.models.custom_user import GlobalRole
from app.jobs import expire_budget_boosts as boost_job
from app.jobs import expire_memberships as membership_job
from app.jobs import reset_team_membership_budget as reset_job
from app.main import app
from app.services.litellm_totals import NO_BUDGET, NO_RATE, totals_of
from app.services.member_budget_boost import (
    active_boost,
    applied_budgets,
    apply_member_budget_boost,
    resolve_effective_budget,
)
from app.services.model_budgets import DOLLAR, Subject
from app.services.team_membership import remove_member_from_team
from tests.conftest import KEY1, KEY3, person, sign_in
from tests.test_litellm_totals import common, like_litellm, own, row_of
from tests.test_subject_limits import (  # noqa: F401
    budget,
    budgets,
    limit,
    limits,
    litellm,
    raise_for_a_time,
    rows,
    save,
    spend,
)

EACH = Subject("team_user", "team-x")
HONG = Subject("team_user", "team-x", "HONG")
OF_HONG = ("team_user", "team-x", "HONG", "*")


@pytest.fixture
def portal(client, db, litellm, monkeypatch):  # noqa: F811
    app.dependency_overrides[get_litellm_client] = lambda: litellm
    sign_in(person("ADMIN", GlobalRole.SUPER_USER), db)
    monkeypatch.setattr(settings, "external_api_key", "shared")
    client.headers["X-Api-Key"] = "shared"
    return client


# ─── The budget of one member ─────────────────────────────────


async def change(portal, **more):
    return await portal.put("/api/teams/team-x/members/HONG/budget", json={"max_budget": 70, **more})


async def test_without_a_new_budget_nothing_but_litellm_changes(portal, db, litellm):  # noqa: F811
    assert (await change(portal, tpm_limit=5)).status_code == 200
    assert await budgets(db) == {}
    litellm.update_team_member.assert_awaited_once_with(
        "team-x", "HONG", max_budget_in_team=70, tpm_limit=5, rpm_limit=None
    )


async def test_the_new_budget_of_a_member_follows(portal, db, litellm):  # noqa: F811
    await budget(db, EACH, "*", 30)
    assert (await change(portal, tpm_limit=5)).status_code == 200
    assert (await budgets(db))[OF_HONG] == 70
    # Both count by the month now.
    litellm.patch_team_member.assert_awaited_once_with(
        "team-x", "HONG", max_budget_in_team=70, budget_duration="1mo", tpm_limit=5
    )


async def test_the_new_rate_of_a_member_follows(portal, db, litellm):  # noqa: F811
    assert (await change(portal, tpm_limit=5)).status_code == 200
    assert await limits(db) == {}
    await limit(db, EACH, "*", tpm=30, rpm=3)
    assert (await change(portal)).status_code == 200
    assert OF_HONG not in await limits(db)
    assert (await change(portal, tpm_limit=5)).status_code == 200
    assert (await limits(db))[OF_HONG] == (5, 3)
    assert await budgets(db) == {}


async def test_a_refusal_of_litellm_keeps_the_new_budget(portal, db, litellm):  # noqa: F811
    await budget(db, HONG, "*", 30)
    litellm.patch_team_member.side_effect = RuntimeError("down")
    with pytest.raises(RuntimeError):
        await change(portal)
    await db.rollback()  # what get_db does
    assert await budgets(db) == {OF_HONG: 30}


async def test_a_new_budget_cannot_change_while_it_is_raised(portal, db, litellm):  # noqa: F811
    await raise_for_a_time(db, 150)
    assert (await change(portal)).status_code == 200  # as before where no new budget applies
    await budget(db, HONG, "*", 50)
    litellm.reset_mock()
    assert (await change(portal)).status_code == 409
    assert not litellm.patch_team_member.called and not litellm.update_team_member.called


async def test_only_a_member_can_get_a_budget(portal, db, litellm):  # noqa: F811
    await budget(db, EACH, "*", 50)
    answer = await portal.put("/api/teams/team-x/members/STRANGER/budget", json={"max_budget": 70})
    assert answer.status_code == 404
    assert not litellm.patch_team_member.called and not litellm.update_team_member.called
    await db.rollback()  # what get_db does
    assert await budgets(db) == {("team_user", "team-x", "", "*"): 50}


# ─── The budget that applies ──────────────────────────────────


async def test_the_budget_that_applies_to_each_member(db):
    async def shown():
        found = await applied_budgets(db, db, "team-x", ["HONG", "KIM", "STRANGER"])
        return {user_id: applied.budget for user_id, applied in found.items()}

    assert await shown() == {"HONG": None, "KIM": None}
    await budget(db, Subject("team_user"), "*", 30)
    await budget(db, HONG, "*", 40)
    assert await shown() == {"HONG": 40, "KIM": 30}  # only the gateway has one
    await raise_for_a_time(db, 45)
    assert await shown() == {"HONG": 45, "KIM": 30}
    await common(db, budget=50)
    await own(db, budget=None, tpm=5)
    assert await shown() == {"HONG": 50, "KIM": 50}  # a rate of their own hides no budget
    await db.execute(text("UPDATE \"LiteLLM_BudgetTable\" SET max_budget = 60 WHERE budget_id = 'own-HONG'"))
    assert await shown() == {"HONG": 60, "KIM": 50}


async def test_the_rate_that_applies_to_each_member(db):
    """Both hold them, so it is the smaller one."""

    async def shown():
        found = await applied_budgets(db, db, "team-x", ["HONG", "KIM"])
        return {user_id: (applied.tpm, applied.rpm) for user_id, applied in found.items()}

    assert await shown() == {"HONG": (None, None), "KIM": (None, None)}
    await limit(db, Subject("team_user"), "*", tpm=30)
    await limit(db, HONG, "*", tpm=40, rpm=4)
    assert await shown() == {"HONG": (40, 4), "KIM": (30, None)}  # only the gateway has one
    await common(db, tpm=35, rpm=NO_RATE)
    assert await shown() == {"HONG": (35, 4), "KIM": (30, None)}


async def test_the_member_list_shows_the_budget_that_applies(portal, db):
    await db.execute(
        text("CREATE TEMP TABLE custom_team_membership(user_id text, team_id text, expires_at timestamp, status text)")
    )
    await db.execute(text('ALTER TABLE "LiteLLM_VerificationToken" ADD key_name text, ADD created_at timestamp'))
    await common(db, budget=50)
    await own(db, budget=None, tpm=5)
    members = (await portal.get("/api/teams/team-x/members")).json()["members"]
    shown = {m["user_id"]: (m["total_max_budget"], m["total_budget_period"]) for m in members}
    assert shown == {"HONG": (50, "1mo"), "KIM": (50, "1mo")}
    await limit(db, EACH, "*", tpm=7)
    members = (await portal.get("/api/teams/team-x/members")).json()["members"]
    assert {m["user_id"]: (m["total_tpm_limit"], m["total_rpm_limit"]) for m in members} == {
        "HONG": (5, None),
        "KIM": (7, 10),
    }


async def test_the_member_list_shows_what_the_gateway_has_for_a_key(portal, db):
    """Beside what LiteLLM has for it: the default, unless the key has a value of its own."""
    await db.execute(
        text("CREATE TEMP TABLE custom_team_membership(user_id text, team_id text, expires_at timestamp, status text)")
    )
    await db.execute(text('ALTER TABLE "LiteLLM_VerificationToken" ADD key_name text, ADD created_at timestamp'))
    await db.execute(text('UPDATE "LiteLLM_VerificationToken" SET tpm_limit = 500 WHERE token = :key'), {"key": KEY1})

    async def shown():
        members = (await portal.get("/api/teams/team-x/members")).json()["members"]
        names = ("tpm_limit", "rpm_limit", "default_tpm", "default_rpm", "own_tpm", "own_rpm")
        return {key["token"]: tuple(key[name] for name in names) for m in members for key in m["keys"]}

    assert await shown() == {KEY1: (500, None, None, None, None, None), KEY3: (None,) * 6}
    await limit(db, Subject("key"), "*", tpm=100, rpm=6)
    await limit(db, Subject("key"), "glm-5", tpm=1)
    await limit(db, Subject("key", key_hash=KEY3), "*", tpm=900)
    assert await shown() == {KEY1: (500, None, 100, 6, None, None), KEY3: (None, None, None, None, 900, None)}


async def test_my_budget_in_a_team(client, db):
    """LiteLLM's stands beside the one that applies, wherever that comes from."""
    for column in ("key_name text", "expires timestamp", "created_at timestamp"):
        await db.execute(text(f'ALTER TABLE "LiteLLM_VerificationToken" ADD {column}'))
    sign_in(person("HONG"), db)

    async def shown():
        mine = (await client.get("/api/teams/team-x")).json()["my_membership"]
        return mine["max_budget"], mine["applied_budget"], mine["applied_period"]

    await budget(db, EACH, "*", 30)
    await db.execute(text("UPDATE custom_model_budget SET period = '1d'"))
    assert await shown() == (None, 30, "1d")
    await limit(db, HONG, "*", rpm=4)
    mine = (await client.get("/api/teams/team-x")).json()["my_membership"]
    assert (mine["tpm_limit"], mine["rpm_limit"]) == (None, 4)
    await common(db, budget=50)
    await own(db, budget=None, tpm=5)
    assert await shown() == (50, 50, "1mo")


# ─── Leaving a team ───────────────────────────────────────────


async def leave_by_hand(db, litellm, _):  # noqa: F811
    await remove_member_from_team(litellm, db, db, team_id="team-x", user_id="HONG")


async def leave_by_time(db, _, monkeypatch):  # noqa: F811
    @asynccontextmanager
    async def session():
        yield db

    monkeypatch.setattr(membership_job, "async_session_factory", session)
    monkeypatch.setattr(membership_job, "litellm_session_factory", session)
    await db.execute(text('ALTER TABLE "LiteLLM_TeamTable" ADD COLUMN members_with_roles jsonb'))
    assert await membership_job.expire_memberships() == {"processed": 1, "errors": 0}


@pytest.mark.parametrize("leave", [leave_by_hand, leave_by_time])
async def test_nothing_waits_for_someone_who_left_the_team(db, litellm, monkeypatch, leave):  # noqa: F811
    await db.execute(
        text(
            "CREATE TEMP TABLE custom_team_membership AS SELECT 1 AS id, 'HONG' AS user_id, 'team-x' AS team_id, "
            "timestamp '2026-01-01' AS expires_at, 'active' AS status"
        )
    )
    other_team, other_member = Subject("team_user", "team-y", "HONG"), Subject("team_user", "team-x", "KIM")
    stay = [EACH, other_team, other_member, Subject("user", user_id="HONG")]
    for subject in [HONG, *stay]:
        await budget(db, subject, "*", 5)
        await limit(db, subject, tpm=5)
    await raise_for_a_time(db, 150)
    await leave(db, litellm, monkeypatch)
    left = {tuple(subject)[:3] for subject in stay}
    assert {key[:3] for key in await budgets(db)} == {key[:3] for key in await limits(db)} == left
    assert await active_boost(db, "team-x", "HONG") is None  # should they come back before it ends


# ─── The budget of a team ─────────────────────────────────────


async def test_the_new_budget_of_a_team_follows_the_external_api(portal, db):
    by_id, by_name = "/api/external/teams/team-x/budget", "/api/external/teams/by-name/X/budget"
    assert (await portal.put(by_id, json={"max_budget": 5})).status_code == 200
    assert await budgets(db) == {}
    await budget(db, Subject("team", "team-x"), "*", 30)
    assert (await portal.put(by_id, json={"tpm_limit": 5})).status_code == 200
    assert await budgets(db) == {("team", "team-x", "", "*"): 30}
    assert (await portal.put(by_id, json={"max_budget": 40})).status_code == 200
    assert await budgets(db) == {("team", "team-x", "", "*"): 40}
    assert (await portal.put(by_name, json={"max_budget": 41})).status_code == 200
    assert await budgets(db) == {("team", "team-x", "", "*"): 41}
    assert (await portal.put(by_name, json={"max_budget": None})).status_code == 200
    assert await budgets(db) == {}


async def test_the_new_rate_of_a_team_follows_the_external_api(portal, db):
    by_id, by_name = "/api/external/teams/team-x/budget", "/api/external/teams/by-name/X/budget"
    of_team = ("team", "team-x", "", "*")
    assert (await portal.put(by_id, json={"tpm_limit": 5})).status_code == 200
    assert await limits(db) == {}
    await limit(db, Subject("team", "team-x"), "*", tpm=30, rpm=3)
    assert (await portal.put(by_id, json={"max_budget": 5})).status_code == 200
    assert await limits(db) == {of_team: (30, 3)}
    # The rate has no period, so an odd one of the budget changes nothing about it.
    assert (await portal.put(by_id, json={"tpm_limit": 40, "budget_duration": "2mo"})).status_code == 200
    assert await limits(db) == {of_team: (40, 3)}
    assert (await portal.put(by_name, json={"tpm_limit": None, "rpm_limit": None})).status_code == 200
    assert (await budgets(db), await limits(db)) == ({}, {})


async def test_an_amount_for_a_period_nobody_can_choose_here_is_only_litellms(portal, db):
    await budget(db, Subject("team", "team-x"), "*", 30)
    body = {"max_budget": 5, "budget_duration": "2mo"}
    assert (await portal.put("/api/external/teams/team-x/budget", json=body)).status_code == 200
    assert await budgets(db) == {("team", "team-x", "", "*"): 30}


async def test_a_team_made_by_the_external_api_is_not_held_by_the_default(portal, db, litellm):  # noqa: F811
    await budget(db, Subject("team"), "*", 30)
    await limit(db, Subject("team"), "*", tpm=30, rpm=3)
    litellm.create_team.return_value = {"team_id": "new"}
    body = {"max_budget": 500, "tpm_limit": 500, "create_if_missing": True}
    assert (await portal.put("/api/external/teams/by-name/New/budget", json=body)).json()["status"] == "created"
    assert (await budgets(db))["team", "new", "", "*"] == 500
    assert (await limits(db))["team", "new", "", "*"] == (500, 3)


# ─── A raise for a time ───────────────────────────────────────


async def told(db, litellm):  # noqa: F811
    answer = await rules_for_gateway(db, db, litellm)
    return {(b["team_id"], b["user_id"], b["model"]): b["nanos"] and b["nanos"] / DOLLAR for b in answer["budgets"]}


async def test_a_raise_has_the_period_of_the_budget_it_raises(db, litellm):  # noqa: F811
    await budget(db, EACH, "*", 5)
    await db.execute(text("UPDATE custom_model_budget SET period = '10d', since = '2026-12-20'"))
    await raise_for_a_time(db, 9)
    raised = (await rules_for_gateway(db, db, litellm))["budgets"]
    assert [(b["user_id"], b["nanos"] // DOLLAR, b["cycle"]) for b in raised] == [
        ("", 5, "10d@2026-12-20"),
        ("HONG", 9, "10d@2026-12-20"),
    ]


async def test_the_gateway_applies_a_raise_while_it_lasts(db, litellm):  # noqa: F811
    await budget(db, EACH, "*", 50)
    await budget(db, EACH, "glm-5", 20)
    before = await told(db, litellm)
    await raise_for_a_time(db, 150)
    assert await told(db, litellm) == before | {("team-x", "HONG", "*"): 150}
    assert await budgets(db) == {("team_user", "team-x", "", "*"): 50, ("team_user", "team-x", "", "glm-5"): 20}
    await db.execute(text("UPDATE custom_member_budget_boost SET expires_at = now() - interval '1 second'"))
    assert await told(db, litellm) == before
    await db.execute(text("UPDATE custom_member_budget_boost SET expires_at = now() + interval '1 day'"))
    await db.execute(text("UPDATE custom_member_budget_boost SET status = 'cancelled'"))
    assert await told(db, litellm) == before


async def test_a_raise_never_lowers_and_makes_no_budget(db, litellm):  # noqa: F811
    await raise_for_a_time(db, 150)
    assert await told(db, litellm) == {}
    await budget(db, HONG, "*", 200)
    assert await told(db, litellm) == {("team-x", "HONG", "*"): 200}
    await db.execute(text("UPDATE custom_model_budget SET nanos = NULL"))
    assert await told(db, litellm) == {("team-x", "HONG", "*"): None}
    await db.execute(text("UPDATE custom_model_budget SET nanos = 5"))
    assert await told(db, litellm) == {("team-x", "HONG", "*"): 150}


async def test_a_member_sees_the_raised_budget(client, db):
    await budget(db, EACH, "*", 50)
    await spend(db, "1" * 64, "HONG", "team-x", 60)
    await raise_for_a_time(db, 150)
    sign_in(person("HONG"), db)
    subjects = (await client.get("/api/me/model-budgets", params={"team_id": "team-x"})).json()["subjects"]
    assert [(m["model"], m["spent"], m["budget"]) for s in subjects for m in s["models"]] == [
        ("*", 60, 150), ("glm-5", 60, None),
    ]  # fmt: skip


async def test_a_budget_only_the_gateway_has_can_be_raised_too(portal, db, litellm):  # noqa: F811
    """LiteLLM is left alone: a budget there would count everything the member ever spent."""
    await budget(db, Subject("team_user"), "*", 50)
    path = "/api/teams/team-x/members/HONG/budget-boost"
    until = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    raised = await portal.post(path, json={"max_budget": 100, "expires_at": until})
    assert (raised.status_code, raised.json()["original_max_budget"]) == (201, 50)
    assert (await told(db, litellm))["team-x", "HONG", "*"] == 100
    assert (await portal.delete(path)).status_code == 200
    assert ("team-x", "HONG", "*") not in await told(db, litellm)
    assert not litellm.update_team_member.called


@pytest.mark.parametrize("amount", ["1e300", "1000000000", "Infinity", "NaN", "-1"])
async def test_an_amount_no_budget_can_have_is_refused_everywhere(portal, db, litellm, amount):  # noqa: F811
    """One such raise would otherwise break the list of budgets for every gateway."""
    await own(db, budget=50)
    until = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    json = {"headers": {"Content-Type": "application/json"}}
    for method, path, body in [
        ("POST", "/api/teams/team-x/members/HONG/budget-boost", f'{{"max_budget": {amount}, "expires_at": "{until}"}}'),
        ("PUT", "/api/teams/team-x/members/HONG/budget", f'{{"max_budget": {amount}}}'),
        ("POST", "/api/team-requests/budget", f'{{"team_id": "team-x", "requested_budget": {amount}}}'),
    ]:
        try:
            assert (await portal.request(method, path, content=body, **json)).status_code in (400, 422), path
        except ValueError as error:  # FastAPI refuses these too, but cannot write them into its answer
            assert "not JSON compliant" in str(error)
    with pytest.raises(HTTPException) as refused:
        await apply_member_budget_boost(
            db, litellm, db, team_id="team-x", user_id="HONG", boost_max_budget=float(amount),
            expires_at=datetime.now(UTC) + timedelta(days=1), created_by="ADMIN",
        )  # fmt: skip
    assert refused.value.status_code == 400  # a request made before the bound existed
    assert not litellm.update_team_member.called


async def test_a_raise_out_of_bounds_that_is_already_stored_does_not_count(db, litellm):  # noqa: F811
    await budget(db, EACH, "*", 50)
    await raise_for_a_time(db, 1e300)
    assert await told(db, litellm) == {("team-x", "", "*"): 50}


async def test_the_end_of_a_raise_puts_the_budget_back_even_if_litellm_lost_it(portal, db, litellm):  # noqa: F811
    await raise_for_a_time(db, 150)
    assert (await portal.delete("/api/teams/team-x/members/HONG/budget-boost")).status_code == 200
    litellm.update_team_member.assert_awaited_once_with("team-x", "HONG", max_budget_in_team=50)


async def end_by_hand(portal, *_):
    assert (await portal.delete("/api/teams/team-x/members/HONG/budget-boost")).status_code == 200


async def end_by_time(_, db, litellm, monkeypatch):  # noqa: F811
    @asynccontextmanager
    async def session():
        yield db

    monkeypatch.setattr(boost_job, "async_session_factory", session)
    monkeypatch.setattr(boost_job, "litellm_session_factory", session)
    monkeypatch.setattr(boost_job, "LiteLLMClient", lambda: litellm)
    assert await boost_job.revert_expired_boosts(datetime.now(UTC) + timedelta(days=9)) == 1


async def start_raise(portal, amount=200):
    until = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    path = "/api/teams/team-x/members/HONG/budget-boost"
    assert (await portal.post(path, json={"max_budget": amount, "expires_at": until})).status_code == 201


@pytest.mark.parametrize("end", [end_by_hand, end_by_time])
async def test_a_member_follows_the_team_again_after_a_raise(portal, db, litellm, monkeypatch, end):  # noqa: F811
    await common(db, budget=100)
    await budget(db, EACH, "*", 100)
    like_litellm(litellm, db)
    await start_raise(portal)
    assert await resolve_effective_budget(db, "team-x", "HONG") == 200
    await end(portal, db, litellm, monkeypatch)
    assert await row_of(db) == "common"
    await save(db, litellm, EACH, {"model": "*", "budget": 300})
    assert await resolve_effective_budget(db, "team-x", "HONG") == 300
    hong = (await rows(db, litellm, HONG))["*"]
    assert (hong["budget"], hong["litellm"]["state"]) == (300, "same")
    assert not (hong["own_budget"] or hong["own_rate"] or hong["litellm"]["own"])


async def test_the_teams_budget_may_change_while_a_member_is_raised(portal, db, litellm, monkeypatch):  # noqa: F811
    await common(db, budget=100)
    like_litellm(litellm, db)
    await start_raise(portal)
    await db.execute(text("UPDATE custom_member_budget_boost SET created_at = now() - interval '1 hour'"))
    # The first new budget of the team keeps members' own ones. A raise is not one.
    await save(db, litellm, EACH, {"model": "*", "budget": 300})
    assert OF_HONG not in await budgets(db)
    await end_by_hand(portal)
    assert (await row_of(db), await resolve_effective_budget(db, "team-x", "HONG")) == ("common", 300)


async def test_without_new_budgets_a_raise_leaves_nothing_behind_either(portal, db, litellm):  # noqa: F811
    await common(db, budget=100)
    like_litellm(litellm, db)
    await start_raise(portal)
    await end_by_hand(portal)
    assert await row_of(db) == "common"


@pytest.mark.parametrize("new", [(EACH, HONG), (EACH,), ()])
async def test_a_budget_of_their_own_comes_back_after_a_raise(portal, db, litellm, new):  # noqa: F811
    """Also one that only LiteLLM knows."""
    await common(db, budget=100)
    await own(db, budget=80, tpm=7, rpm=7)
    for subject in new:
        await budget(db, subject, "*", 80 if subject.user_id else 100)
    like_litellm(litellm, db)
    await start_raise(portal)
    await end_by_hand(portal)
    now = await totals_of(db, HONG)
    assert (now.own, now.budget, now.tpm, now.rpm) == (True, 80, 7, 7)


async def test_a_rate_of_their_own_outlives_a_raise(portal, db, litellm):  # noqa: F811
    await common(db, budget=100)
    await budget(db, EACH, "*", 100)
    like_litellm(litellm, db)
    await save(db, litellm, HONG, {"model": "*", "tpm": 7, "rpm": 7})
    await start_raise(portal)
    await end_by_hand(portal)
    now = await totals_of(db, HONG)
    assert (now.budget, now.applied_budget, now.tpm, now.rpm) == (None, 100, 7, 7)


async def test_a_member_litellm_already_put_back_needs_nothing(portal, db, litellm):  # noqa: F811
    await common(db, budget=100)
    await budget(db, EACH, "*", 100)
    await start_raise(portal)  # nothing happens in LiteLLM, so the member still follows the team
    litellm.reset_mock()
    await end_by_hand(portal)
    assert not litellm.update_team_member.called and not litellm.patch_team_member.called


# ─── "No limit" of one member ─────────────────────────────────


async def test_no_limit_is_never_shown_as_a_number(portal, db):
    await common(db, budget=50)
    await own(db, budget=NO_BUDGET, tpm=NO_RATE, rpm=NO_RATE)
    assert await resolve_effective_budget(db, "team-x", "HONG") is None
    boost = {"max_budget": 100, "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat()}
    assert (await portal.post("/api/teams/team-x/members/HONG/budget-boost", json=boost)).status_code == 400


# ─── A new month in LiteLLM ───────────────────────────────────


async def test_the_reset_of_member_spend_knows_a_budget_by_the_month(db, monkeypatch):
    @asynccontextmanager
    async def session():
        yield db

    monkeypatch.setattr(reset_job, "litellm_session_factory", session)
    await own(db, budget=50, spend=12)
    await db.execute(
        text("""UPDATE "LiteLLM_BudgetTable" SET budget_duration = '1mo', budget_reset_at = '2026-01-01'""")
    )
    assert (await reset_job.reset_team_membership_budgets())["processed"] == 1
    spent, again = (
        await db.execute(
            text(
                'SELECT m.spend, b.budget_reset_at FROM "LiteLLM_TeamMembership" m '
                'JOIN "LiteLLM_BudgetTable" b ON b.budget_id = m.budget_id'
            )
        )
    ).one()
    # Midnight in Korea on the first of a month, in UTC as LiteLLM keeps it.
    korea = again + timedelta(hours=9)
    assert (spent, korea.day, korea.hour) == (0, 1, 0)
    assert timedelta(0) < again - datetime.now(UTC).replace(tzinfo=None) <= timedelta(days=31)

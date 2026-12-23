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
from app.jobs import reset_team_membership_budget as reset_job
from app.main import app
from app.services.litellm_totals import NO_BUDGET, NO_RATE
from app.services.member_budget_boost import apply_member_budget_boost, resolve_effective_budget
from app.services.model_budgets import DOLLAR, Subject
from tests.conftest import person, sign_in
from tests.test_litellm_totals import common, own
from tests.test_subject_limits import budget, budgets, litellm, raise_for_a_time, spend  # noqa: F401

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


async def test_an_amount_for_another_period_says_nothing_about_a_month(portal, db):
    await budget(db, Subject("team", "team-x"), "*", 30)
    body = {"max_budget": 5, "budget_duration": "7d"}
    assert (await portal.put("/api/external/teams/team-x/budget", json=body)).status_code == 200
    assert await budgets(db) == {("team", "team-x", "", "*"): 30}


async def test_a_team_made_by_the_external_api_is_not_held_by_the_default(portal, db, litellm):  # noqa: F811
    await budget(db, Subject("team"), "*", 30)
    litellm.create_team.return_value = {"team_id": "new"}
    body = {"max_budget": 500, "create_if_missing": True}
    assert (await portal.put("/api/external/teams/by-name/New/budget", json=body)).json()["status"] == "created"
    assert (await budgets(db))["team", "new", "", "*"] == 500


# ─── A raise for a time ───────────────────────────────────────


async def told(db, litellm):  # noqa: F811
    answer = await rules_for_gateway(db, litellm)
    return {(b["team_id"], b["user_id"], b["model"]): b["nanos"] and b["nanos"] / DOLLAR for b in answer["budgets"]}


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

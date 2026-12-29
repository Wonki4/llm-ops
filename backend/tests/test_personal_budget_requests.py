"""People ask for a larger personal budget, and a super user answers."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.clients.litellm import get_litellm_client
from app.db.models.custom_user import GlobalRole
from app.main import app
from app.services import model_rate_limits, personal_budget_requests
from app.services.personal_raises import raises_of
from tests.conftest import person, sign_in
from tests.test_people_budgets import AT, EVERYONE, group, known, used
from tests.test_personal_raises import clock, told  # noqa: F401
from tests.test_subject_limits import budget, budgets, litellm  # noqa: F401

ADMIN = person("ADMIN", GlobalRole.SUPER_USER)
A, B = person("A"), person("B")
PATH = "/api/personal-budget-requests"
SETTINGS = "/api/settings"
WHY = "평가 데이터를 이번 주에 만들어야 합니다."


@pytest.fixture(autouse=True)
def requests_clock(clock, monkeypatch):  # noqa: F811
    monkeypatch.setattr(personal_budget_requests, "_now", clock)


@pytest.fixture
async def portal(client, db, litellm):  # noqa: F811
    app.dependency_overrides[get_litellm_client] = lambda: litellm
    await db.execute(
        text("INSERT INTO custom_portal_settings(key, value) VALUES ('personal_keys_beta_enabled', 'true')")
    )
    await db.execute(
        text("INSERT INTO custom_users VALUES ('A','a@example.com','홍길동',NULL), ('B','b@example.com','이영희',NULL)")
    )
    for name in ("A", "B"):
        await known(db, name, ["dev"])
        await used(db, name, 10)
    await budget(db, EVERYONE, "*", 10)
    client.db = db
    return client


async def ask(client, who=A, amount=20, once=True, message=WHY):
    sign_in(who, client.db)
    return await client.post(PATH, json={"budget": amount, "once": once, "message": message})


async def sent(client, **what):
    answer = await ask(client, **what)
    assert answer.status_code == 201, answer.text
    return answer.json()["id"]


async def review(client, request_id, action="approve", who=ADMIN, **body):
    sign_in(who, client.db)
    return await client.post(f"{PATH}/{request_id}/{action}", json=body)


async def mine(client, who=A):
    sign_in(who, client.db)
    return (await client.get(f"{PATH}/mine")).json()


async def listed(client, **params):
    sign_in(ADMIN, client.db)
    answer = await client.get(PATH, params=params)
    assert answer.status_code == 200, answer.text
    return answer.json()


def detail(answer):
    return answer.status_code, answer.json()["detail"]


# ─── Asking ───────────────────────────────────────────────────


async def test_someone_asks_and_sees_it(portal):
    assert await mine(portal) == {"enabled": True, "max_budget": None, "requests": []}
    answer = await ask(portal, message=f"  {WHY} ")
    assert answer.status_code == 201
    item = answer.json()
    assert item.pop("id") and item.pop("created_at")
    assert item == {
        "user_id": "A", "budget": 20, "period": "1mo", "once": True, "ends_at": "2027-01-01T00:00:00+09:00",
        "message": WHY,
        "status": "pending", "approved": None, "reviewed_by": None, "reviewed_at": None, "comment": None,
    }  # fmt: skip
    assert [r["budget"] for r in (await mine(portal))["requests"]] == [20]
    assert (await mine(portal, B))["requests"] == []


async def test_one_waits_at_a_time(portal):
    first = await sent(portal)
    assert detail(await ask(portal, amount=30)) == (409, "You already have a request that is waiting")
    await sent(portal, who=B)
    sign_in(A, portal.db)
    answer = await portal.delete(f"{PATH}/{first}")
    assert (answer.status_code, answer.json()["status"]) == (200, "cancelled")
    assert detail(await portal.delete(f"{PATH}/{first}")) == (400, "Request already cancelled")
    await sent(portal, amount=30, once=False)
    assert [(r["budget"], r["status"]) for r in (await mine(portal))["requests"]] == [
        (30, "pending"),
        (20, "cancelled"),
    ]


async def test_what_cannot_be_asked_for(portal):
    db = portal.db
    already = "The budget for all models is $10.00 already. Ask for more."
    for amount in (10, 0.01):
        assert detail(await ask(portal, amount=amount)) == (422, already)
    for wrong in (0, -5, 10**9, 20.001, "x", None):
        assert (await ask(portal, amount=wrong)).status_code == 422, wrong
    for message in ("", "  ", None, "x" * 2001):
        assert (await ask(portal, message=message)).status_code == 422
    await db.execute(text("UPDATE custom_model_budget SET nanos = NULL"))
    nothing = "You have no budget over all models that could be raised"
    assert detail(await ask(portal)) == (409, nothing)
    await db.execute(text("DELETE FROM custom_model_budget"))
    await db.execute(text("""UPDATE "LiteLLM_UserTable" SET max_budget = 5"""))
    assert detail(await ask(portal)) == (409, nothing), "the old budget is LiteLLM's alone"


async def test_only_who_has_personal_keys_asks(portal):
    await portal.db.execute(text("""UPDATE "LiteLLM_UserTable" SET models = '{no-default-models}'"""))
    assert (await ask(portal)).status_code == 403
    assert (await ask(portal, who=person("GONE"))).status_code == 403


async def test_a_budget_of_nothing_can_be_asked_for_more(portal):
    await portal.db.execute(text("UPDATE custom_model_budget SET nanos = 0"))
    await sent(portal, amount=5)


async def test_with_a_raise_that_lasts(portal):
    """Until the period ends the person has $25 of it. For good they still have $10."""
    sign_in(ADMIN, portal.db)
    await portal.put("/api/admin/limits/users/A/raise", json={"rows": [{"model": "*", "budget": 25}]})
    already = "The budget for all models is $25.00 already. Ask for more."
    assert detail(await ask(portal, amount=20)) == (422, already)
    await sent(portal, amount=20, once=False)


async def test_an_administrator_turns_it_off_and_sets_the_most(portal):
    sign_in(ADMIN, portal.db)
    names = ("personal_budget_requests_enabled", "personal_budget_request_max")
    assert [(await portal.get(SETTINGS)).json()[n] for n in names] == [True, None]
    answer = await portal.put(SETTINGS, json={names[1]: 50.5})
    assert [answer.json()[n] for n in names] == [True, 50.5]
    assert detail(await ask(portal, amount=50.51)) == (422, "You can ask for $50.50 at most")
    waiting = await sent(portal, amount=50.5)
    sign_in(ADMIN, portal.db)
    assert (await portal.put(SETTINGS, json={names[0]: False})).json()[names[0]] is False
    assert detail(await ask(portal, who=B)) == (403, "Requests for a larger personal budget are turned off")
    found = await mine(portal)
    assert (found["enabled"], found["max_budget"], len(found["requests"])) == (False, 50.5, 1)
    assert (await review(portal, waiting)).status_code == 200, "what waits already is still answered"
    answer = await portal.put(SETTINGS, json={names[0]: True, names[1]: None})
    assert [answer.json()[n] for n in names] == [True, None]
    for wrong in (0, -1, 10**9, 1.001):
        assert (await portal.put(SETTINGS, json={names[1]: wrong})).status_code == 422
    sign_in(A, portal.db)
    assert (await portal.put(SETTINGS, json={names[1]: 5})).status_code == 403


async def test_strangers(portal):
    waiting = await sent(portal)
    for who in (B, person("LEAD")):
        sign_in(who, portal.db)
        assert (await portal.delete(f"{PATH}/{waiting}")).status_code == 404
        assert (await portal.get(PATH)).status_code == 403
        assert (await portal.get(f"{PATH}/{waiting}/history")).status_code == 403
        for action in ("approve", "reject"):
            assert (await review(portal, waiting, action, who=who)).status_code == 403
    assert (await review(portal, waiting, who=A)).status_code == 403, "not one's own either"
    sign_in(ADMIN, portal.db)
    for path in ("0" * 32, "x"):
        for action in ("approve", "reject"):
            assert (await review(portal, path, action)).status_code in (404, 422)


# ─── Answering ────────────────────────────────────────────────


async def test_approved_for_this_period(portal, litellm, clock):  # noqa: F811
    answer = await review(portal, await sent(portal))
    assert (answer.status_code, answer.json()["status"]) == (200, "approved")
    assert answer.json()["approved"] == {"budget": 20, "once": True}
    assert await told(portal.db, litellm) == [(20, "1mo")]
    assert await budgets(portal.db) == {("user", "", "", "*"): 10}, "nothing of their own stays behind"
    clock.now = datetime(2026, 12, 31, 15, tzinfo=UTC)
    assert await told(portal.db, litellm) == []
    seen = (await mine(portal))["requests"][0]
    assert (seen["status"], seen["reviewed_by"], seen["reviewed_at"]) == ("approved", "ADMIN", AT.isoformat())


async def test_approved_for_good(portal, litellm):  # noqa: F811
    await portal.db.execute(text("UPDATE custom_model_budget SET period = '7d'"))
    assert (await review(portal, await sent(portal, once=False))).status_code == 200
    assert await budgets(portal.db) == {("user", "", "", "*"): 10, ("user", "", "A", "*"): 20}
    assert await told(portal.db, litellm) == [(20, "7d")]
    assert not litellm.method_calls or {c[0] for c in litellm.method_calls} == {"get_model_info"}


async def test_an_administrator_answers_with_something_else(portal, litellm):  # noqa: F811
    answer = await review(
        portal, await sent(portal, once=False), budget=12.5, once=True, comment=" 이번 달만 드립니다. "
    )
    assert answer.json()["approved"] == {"budget": 12.5, "once": True}
    assert await told(portal.db, litellm) == [(12.5, "1mo")]
    seen = (await mine(portal))["requests"][0]
    assert (seen["budget"], seen["once"], seen["comment"]) == (20, False, "이번 달만 드립니다.")
    await review(portal, await sent(portal, who=B), once=False, budget=15)
    assert await told(portal.db, litellm, user="B") == [(15, "1mo")]
    assert ("user", "", "B", "*") in await budgets(portal.db)


async def test_a_larger_raise_stays(portal, litellm):  # noqa: F811
    waiting = await sent(portal, amount=20, once=False)
    raised = {"rows": [{"model": "*", "budget": 40}]}
    await portal.put("/api/admin/limits/users/A/raise", json=raised)
    sign_in(ADMIN, portal.db)
    assert (await portal.put("/api/admin/limits/users/A/raise", json=raised)).status_code == 200
    assert detail(await review(portal, waiting, once=True)) == (
        422,
        "The budget for all models is $40.00 already. A raise must be more.",
    )
    assert (await review(portal, waiting)).status_code == 200
    assert await told(portal.db, litellm) == [(40, "1mo")]
    await review(portal, await sent(portal, amount=60, once=False))
    assert await told(portal.db, litellm) == [(60, "1mo")]
    assert await raises_of(portal.db, AT) == {}, "a smaller one would come back with the default"


async def test_rejected(portal, litellm):  # noqa: F811
    waiting = await sent(portal)
    answer = await review(portal, waiting, "reject", comment="그룹에 넣어 드렸습니다.")
    assert (answer.status_code, answer.json()["status"], answer.json()["approved"]) == (200, "rejected", None)
    assert await told(portal.db, litellm) == []
    assert (await mine(portal))["requests"][0]["comment"] == "그룹에 넣어 드렸습니다."
    for action in ("approve", "reject"):
        assert detail(await review(portal, waiting, action)) == (400, "Request already rejected")
    await sent(portal)


async def test_answered_once(portal, litellm):  # noqa: F811
    waiting = await sent(portal)
    await review(portal, waiting)
    for action, other in (("approve", {"budget": 99}), ("reject", {})):
        assert detail(await review(portal, waiting, action, **other)) == (400, "Request already approved")
    assert await told(portal.db, litellm) == [(20, "1mo")]


async def test_when_things_changed_meanwhile(portal, litellm):  # noqa: F811
    once, for_good = await sent(portal), await sent(portal, who=B, once=False)
    await budget(portal.db, group("dev"), "*", 30)
    already = "The budget for all models is $30.00 already. A raise must be more."
    for waiting in (once, for_good):
        assert detail(await review(portal, waiting)) == (422, already)
    await portal.db.execute(text("UPDATE custom_model_budget SET nanos = NULL WHERE scope = 'group'"))
    for waiting in (once, for_good):
        assert detail(await review(portal, waiting)) == (409, "There is no budget to raise for all models")
    await portal.db.execute(text("""UPDATE "LiteLLM_UserTable" SET models = '{}'"""))
    for waiting in (once, for_good):
        assert detail(await review(portal, waiting)) == (409, "This person has no access to personal keys any more")
    assert (await listed(portal))["waiting"] == 2, "they still wait"
    assert (await review(portal, once, "reject")).status_code == 200


async def test_a_request_is_for_the_period_it_was_sent_in(portal, litellm):  # noqa: F811
    """$20 a month must not become $20 a day."""
    once, for_good = await sent(portal), await sent(portal, who=B, once=False)
    await portal.db.execute(text("UPDATE custom_model_budget SET nanos = 1000000000, period = '1d'"))
    changed = (
        "The period of the budget was changed from 1mo to 1d after this was asked for. "
        "Reject it, so that the person can ask again."
    )
    for waiting in (once, for_good):
        for answer in ({}, {"budget": 3}, {"budget": 3, "once": True}):
            assert detail(await review(portal, waiting, **answer)) == (409, changed)
    assert await budgets(portal.db) == {("user", "", "", "*"): 1}
    assert await told(portal.db, litellm) == []
    assert [i["period"] for i in (await listed(portal))["items"]] == ["1mo", "1mo"]
    assert (await review(portal, once, "reject")).status_code == 200
    assert (await review(portal, await sent(portal, amount=2))).status_code == 200


async def test_nothing_is_half_saved(portal, litellm, monkeypatch):  # noqa: F811
    waiting = await sent(portal, once=False)
    litellm.get_model_info.side_effect = TimeoutError
    monkeypatch.setattr(model_rate_limits, "_served", None)
    monkeypatch.setattr(model_rate_limits, "_read_again_at", float("-inf"))
    assert (await review(portal, waiting)).status_code == 502
    await portal.db.rollback()
    assert (await mine(portal))["requests"][0]["status"] == "pending"
    assert await budgets(portal.db) == {("user", "", "", "*"): 10}


# ─── A period that is over ────────────────────────────────────


async def test_a_request_for_a_period_that_ended(portal, clock):  # noqa: F811
    await portal.db.execute(text("UPDATE custom_model_budget SET period = '6h'"))
    once, for_good = await sent(portal), await sent(portal, who=B, once=False)
    clock.now = AT + timedelta(hours=2, minutes=29, seconds=59)
    assert (await listed(portal))["waiting"] == 2
    clock.now = AT + timedelta(hours=2, minutes=30)  # 18:00 in Seoul
    assert (await mine(portal))["requests"][0]["status"] == "expired"
    for action in ("approve", "reject"):
        assert detail(await review(portal, once, action)) == (400, "Request already expired")
    sign_in(A, portal.db)
    assert (await portal.delete(f"{PATH}/{once}")).status_code == 400
    found = await listed(portal)
    assert (found["waiting"], [(i["user_id"], i["status"]) for i in found["items"]]) == (
        1,
        [("B", "pending"), ("A", "expired")],
    )
    assert [i["user_id"] for i in (await listed(portal, status="pending"))["items"]] == ["B"]
    assert [i["user_id"] for i in (await listed(portal, status="expired"))["items"]] == ["A"]
    await sent(portal)
    assert [r["status"] for r in (await mine(portal))["requests"]] == ["pending", "expired"]
    assert (await review(portal, for_good)).status_code == 200


# ─── The list ─────────────────────────────────────────────────


async def test_the_list_shows_who_waits_longest_first(portal, clock):  # noqa: F811
    first = await sent(portal)
    clock.now += timedelta(minutes=1)
    await sent(portal, who=B)
    clock.now += timedelta(minutes=1)
    await review(portal, first, "reject")
    clock.now += timedelta(minutes=1)
    await sent(portal, amount=30)
    found = await listed(portal)
    assert (found["total"], found["waiting"]) == (3, 2)
    assert [(i["user_id"], i["name"], i["budget"], i["status"]) for i in found["items"]] == [
        ("B", "이영희", 20, "pending"),
        ("A", "홍길동", 30, "pending"),
        ("A", "홍길동", 20, "rejected"),
    ]
    page = await listed(portal, page=2, page_size=2)
    assert (page["total"], page["waiting"], [i["status"] for i in page["items"]]) == (3, 2, ["rejected"])
    assert [i["user_id"] for i in (await listed(portal, search="영희"))["items"]] == ["B"]
    assert (await listed(portal, search="b", status="rejected"))["total"] == 0
    assert (await listed(portal, search="nobody"))["waiting"] == 2, "the number on the tab"
    assert (await portal.get(PATH, params={"status": "lost"})).status_code == 422


async def test_a_search_that_finds_everybody(portal):
    """PostgreSQL takes 32,767 values at most, and there are more people than that with the same email domain."""
    await portal.db.execute(
        text(
            "INSERT INTO custom_users SELECT 'P' || n, 'p' || n || '@example.com', NULL, NULL "
            "FROM generate_series(1, 33000) n"
        )
    )
    waiting = await sent(portal)
    assert [i["id"] for i in (await listed(portal, search="example.com"))["items"]] == [waiting]


async def test_what_an_administrator_needs_to_decide(portal):
    await budget(portal.db, group("dev"), "*", 15)
    waiting = await sent(portal)
    item = (await listed(portal))["items"][0]
    assert (item["now"]["spent"], item["has_page"]) == (10, True)
    assert (item["now"]["budget"], item["now"]["source"], item["now"]["group"]) == (15, "group", "dev")
    assert item["blocked_by"] is None
    await budget(portal.db, EVERYONE, "glm-5", 4)
    await budget(portal.db, EVERYONE, "qwen", 0)
    assert (await listed(portal))["items"][0]["blocked_by"] == {"models": ["glm-5"], "old": False}
    await portal.db.execute(text("""UPDATE "LiteLLM_UserTable" SET max_budget = 9, spend = 9"""))
    assert (await listed(portal))["items"][0]["blocked_by"] == {"models": ["glm-5"], "old": True}
    await review(portal, waiting)
    item = (await listed(portal))["items"][0]
    assert (item["now"], item["blocked_by"]) == (None, None), "only while it waits"


async def test_the_requests_before_this_one(portal, clock):  # noqa: F811
    for amount in range(20, 27):
        clock.now += timedelta(minutes=1)
        await review(portal, await sent(portal, amount=amount), "reject")
    await sent(portal, who=B)
    clock.now += timedelta(minutes=1)
    waiting = await sent(portal, amount=50)
    sign_in(ADMIN, portal.db)
    past = (await portal.get(f"{PATH}/{waiting}/history")).json()["requests"]
    assert [r["budget"] for r in past] == [26, 25, 24, 23, 22]


async def test_someone_known_under_another_id_in_litellm(portal, litellm):  # noqa: F811
    await portal.db.execute(text("INSERT INTO custom_users VALUES ('9001', NULL, '박민수', 'C')"))
    await known(portal.db, "C")
    who = person("9001")
    who.litellm_user_id = "C"
    waiting = await sent(portal, who=who)
    items = (await listed(portal))["items"]
    assert [(i["user_id"], i["name"], i["has_page"]) for i in items] == [("C", "박민수", False)]
    await review(portal, waiting)
    assert await told(portal.db, litellm, user="C") == [(20, "1mo")]
    assert (await mine(portal, who))["requests"][0]["status"] == "approved"


async def test_team_requests_know_nothing_of_these(portal):
    await portal.db.run_sync(lambda s: _team_requests(s.connection()))
    before = await _of_teams(portal)
    waiting = await sent(portal)
    assert await _of_teams(portal) == before
    sign_in(ADMIN, portal.db)
    for action in ("approve", "reject"):
        assert (await portal.post(f"/api/team-requests/{waiting}/{action}")).status_code == 404


def _team_requests(connection):
    from app.db.models.custom_team_join_request import CustomTeamJoinRequest

    CustomTeamJoinRequest.__table__.create(connection, checkfirst=True)


async def _of_teams(client):
    sign_in(ADMIN, client.db)
    answers = [await client.get("/api/team-requests", params=params) for params in ({}, {"status": "pending"})]
    return [(answer.status_code, answer.json()) for answer in answers]

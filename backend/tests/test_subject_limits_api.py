"""Who may see and change which table, and the lists of subjects with values of their own."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text

from app.clients.litellm import get_litellm_client
from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_user import GlobalRole
from app.main import app
from app.services.budget_periods import window
from app.services.model_budgets import Subject
from tests.conftest import KEY1, KEY2, KEY3, person, sign_in
from tests.test_litellm_totals import common, own
from tests.test_subject_limits import budget, budgets, limit, litellm, raise_for_a_time, spend  # noqa: F401

TEAM = "/api/teams/team-x/limits/team"
EACH = "/api/teams/team-x/limits/each-member"
MEMBERS = "/api/teams/team-x/limits/members"
MEMBER = "/api/teams/team-x/limits/members/HONG"
USER = "/api/admin/limits/users/HONG"
KEY = f"/api/admin/limits/keys/{KEY1}"
DEFAULT = "/api/admin/limits/defaults/team"
OWN = "/api/admin/limits/own"

ADMIN = person("ADMIN", GlobalRole.SUPER_USER)
LEAD = person("LEAD")


@pytest.fixture
async def portal(client, db, litellm):  # noqa: F811
    """team-x is led by LEAD and team-y by OTHER. HONG and KIM are members of team-x."""
    app.dependency_overrides[get_litellm_client] = lambda: litellm
    await db.execute(text("""UPDATE "LiteLLM_TeamTable" SET admins = '{LEAD}' WHERE team_id = 'team-x'"""))
    await db.execute(text("""UPDATE "LiteLLM_TeamTable" SET admins = '{OTHER}' WHERE team_id = 'team-y'"""))
    await db.execute(
        text("INSERT INTO custom_users VALUES ('HONG','hong@example.com','홍길동',NULL), ('KIM',NULL,'김철수',NULL)")
    )
    await db.commit()
    return client


async def put(client, path, *rows):
    return await client.put(path, json={"rows": list(rows)})


# ─── Who may do what ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("user", "reads", "changes"),
    [
        (ADMIN, {TEAM, EACH, MEMBERS, MEMBER, USER, KEY, DEFAULT, OWN}, {TEAM, EACH, MEMBER, USER, KEY, DEFAULT}),
        (LEAD, {TEAM, EACH, MEMBERS, MEMBER}, {EACH, MEMBER}),
        (person("OTHER"), set(), set()),
        (person("HONG"), set(), set()),
        (person("STRANGER"), set(), set()),
    ],
    ids=["super user", "team admin", "admin of another team", "member", "stranger"],
)
async def test_who_may_read_and_change_what(portal, db, user, reads, changes):
    sign_in(user, db)
    for path in (TEAM, EACH, MEMBERS, MEMBER, USER, KEY, DEFAULT, OWN):
        read = await portal.get(path)
        assert read.status_code == (200 if path in reads else 403), path
        if path in reads - {MEMBERS, OWN}:
            assert read.json()["editable"] is (path in changes), path
    for path in (TEAM, EACH, MEMBER, USER, KEY, DEFAULT):
        saved = await put(portal, path, {"model": "*", "budget": 5})
        assert saved.status_code == (200 if path in changes else 403), path
    assert len(await budgets(db)) == len(changes)


async def test_a_team_admin_changes_only_the_team_in_the_path(portal, db):
    sign_in(LEAD, db)
    saved = await put(portal, EACH, {"model": "glm-5", "budget": 5, "team_id": "team-y", "scope": "team"})
    assert saved.status_code == 200
    assert await budgets(db) == {("team_user", "team-x", "", "glm-5"): 5}
    assert (await put(portal, EACH.replace("team-x", "team-y"), {"model": "glm-5", "budget": 5})).status_code == 403


async def test_someone_outside_the_team_has_no_table_in_it(portal, db):
    sign_in(LEAD, db)
    for name in ("PARK", "hong", "%25"):
        assert (await portal.get(f"{MEMBERS}/{name}")).status_code == 404
        assert (await put(portal, f"{MEMBERS}/{name}", {"model": "glm-5", "budget": 5})).status_code == 404
    assert await budgets(db) == {}


async def test_subjects_that_do_not_exist(portal, db):
    sign_in(ADMIN, db)
    for path in (
        "/api/teams/nowhere/limits/team",
        "/api/teams/nowhere/limits/each-member",
        "/api/teams/nowhere/limits/members",
        "/api/admin/limits/users/NOBODY",
        f"/api/admin/limits/keys/{'9' * 64}",
    ):
        assert (await portal.get(path)).status_code == 404, path
    assert (await portal.get("/api/admin/limits/defaults/organization")).status_code == 422
    assert (await portal.get("/api/admin/limits/keys/sk-a-raw-key")).status_code == 422


async def test_a_person_under_another_id_in_litellm(portal, db, litellm):  # noqa: F811
    await db.execute(text("INSERT INTO custom_users VALUES ('9001','lee@example.com','이영희','LEE')"))
    sign_in(ADMIN, db)
    for name in ("9001", "LEE"):
        assert (await portal.get(f"/api/admin/limits/users/{name}")).json()["user_id"] == "LEE"
    saved = await put(portal, "/api/admin/limits/users/9001", {"model": "*", "budget": 5, "tpm": 1, "rpm": 1})
    assert saved.status_code == 200
    assert await budgets(db) == {("user", "", "LEE", "*"): 5}
    assert litellm.create_user.await_args.args == ("LEE", "lee@example.com")


# ─── Saving ───────────────────────────────────────────────────


async def test_the_answer_of_a_save_is_the_new_table(portal, db):
    sign_in(LEAD, db)
    saved = (await put(portal, MEMBER, {"model": "glm-5", "budget": 5, "tpm": 10, "rpm": None})).json()
    row = next(r for r in saved["rows"] if r["model"] == "glm-5")
    assert (row["budget"], row["own_budget"], row["tpm"], row["rpm"]) == (5, True, 10, None)
    assert (saved["scope"], saved["team_id"], saved["user_id"], saved["editable"]) == (
        "team_user",
        "team-x",
        "HONG",
        True,
    )
    assert await db.scalar(select(Budget.updated_by)) == "LEAD"


@pytest.mark.parametrize("rows", [[], [{"model": "glm-5"}], [{"model": "glm-5", "budget": 1}] * 1001])
async def test_bad_bodies_are_refused(portal, db, rows):
    sign_in(ADMIN, db)
    assert (await put(portal, TEAM, *rows)).status_code == 422


# ─── Members with values of their own ─────────────────────────


async def listed(client, path=MEMBERS, **params):
    answer = await client.get(path, params=params)
    assert answer.status_code == 200, answer.text
    return answer.json()


async def test_members_with_values_of_their_own(portal, db):
    sign_in(LEAD, db)
    assert await listed(portal) == {"total": 0, "items": []}
    await common(db, budget=50, tpm=1000, rpm=10)
    assert (await listed(portal))["total"] == 0
    hong, kim = Subject("team_user", "team-x", "HONG"), Subject("team_user", "team-x", "KIM")
    await budget(db, Subject("team_user", "team-x"), "*", 30)
    await budget(db, hong, "glm-5", 5)
    await limit(db, hong, "glm-5", tpm=5)
    await limit(db, hong, "qwen", tpm=5)
    await budget(db, Subject("team_user", "team-x", "LEFT"), "glm-5", 5)
    await budget(db, Subject("team_user", "team-y", "KIM"), "glm-5", 5)
    await own(db, "KIM", budget=80, spend=3)
    await spend(db, KEY3, "KIM", "team-x", 2.5)
    await raise_for_a_time(db, 150)
    found = await listed(portal)
    assert found["total"] == 2
    first, second = found["items"]
    assert first["boost"].pop("expires_at")
    assert {item.pop("period") for item in found["items"]} == {"1mo"}
    assert first.pop("window") == second.pop("window") == window("1mo", None, datetime.now(UTC)).shown()
    assert first == {
        "user_id": "HONG", "name": "홍길동", "spent": 0, "budget": 30, "tpm": 1000, "rpm": 10, "models": 2,
        "boost": {"budget": 150},
    }  # fmt: skip
    # LiteLLM holds KIM at 80, but the new budget of each member applies to them as well.
    assert second == {
        "user_id": "KIM", "name": "김철수", "spent": 2.5, "budget": 30, "tpm": None, "rpm": None, "models": 0,
        "boost": None,
    }  # fmt: skip
    await budget(db, kim, "*", 80)
    assert (await listed(portal))["items"][1]["budget"] == 80


async def test_the_list_of_members_is_searched_and_in_pages(portal, db):
    sign_in(LEAD, db)
    for name in ("HONG", "KIM"):
        await budget(db, Subject("team_user", "team-x", name), "glm-5", 5)
    assert [m["user_id"] for m in (await listed(portal, search="철수"))["items"]] == ["KIM"]
    assert [m["user_id"] for m in (await listed(portal, search="hon"))["items"]] == ["HONG"]
    second = await listed(portal, page=2, page_size=1)
    assert (second["total"], [m["user_id"] for m in second["items"]]) == (2, ["KIM"])


# ─── Everyone with values of their own ────────────────────────


async def test_everyone_with_values_of_their_own(portal, db):
    sign_in(ADMIN, db)
    for scope in ("user", "team", "team_user", "key"):
        await budget(db, Subject(scope), "glm-5", 5)
    await budget(db, Subject("user", user_id="HONG"), "glm-5", 5)
    await limit(db, Subject("user", user_id="HONG"), "qwen", tpm=5)
    await budget(db, Subject("team", "team-x"), "*", 5)
    await budget(db, Subject("team", "gone"), "*", 5)
    await budget(db, Subject("team_user", "team-x"), "*", 5)
    await budget(db, Subject("team_user", "team-x", "KIM"), "*", 5)
    await budget(db, Subject("key", key_hash=KEY2), "*", 5)
    await budget(db, Subject("key", key_hash="9" * 64), "*", 5)
    found = await listed(portal, OWN)
    fields = ("scope", "team_alias", "user_id", "name", "key_alias", "key_owner", "models", "total")
    assert [tuple(i[f] for f in fields) for i in found["items"]] == [
        ("user", None, "HONG", "홍길동", None, None, 2, False),
        ("team", "X", "", None, None, None, 0, True),
        ("team_user", "X", "", None, None, None, 0, True),
        ("team_user", "X", "KIM", "김철수", None, None, 0, True),
        ("key", None, "", None, "hong-2", "HONG", 0, True),
    ]
    assert found["total"] == 5
    assert (await listed(portal, OWN, scope="key"))["total"] == 1
    assert [i["user_id"] for i in (await listed(portal, OWN, search="철수"))["items"]] == ["KIM"]
    assert [i["scope"] for i in (await listed(portal, OWN, search="hong"))["items"]] == ["user", "key"]
    assert [i["scope"] for i in (await listed(portal, OWN, page=2, page_size=4))["items"]] == ["key"]


async def test_the_old_limits_of_a_key_change_without_its_total(portal, db, litellm):  # noqa: F811
    sign_in(person("ADMIN", GlobalRole.SUPER_USER), db)
    path = f"/api/admin/users/HONG/keys/{KEY1}/limits"
    limits = {"model_tpm_limit": {"glm-5": 5}, "model_rpm_limit": {}}
    assert (await portal.patch(path, json=limits)).status_code == 200
    litellm.update_key.assert_awaited_once_with(KEY1, **limits)
    assert (await portal.patch(path, json={"tpm_limit": None, "rpm_limit": 7})).status_code == 200
    litellm.update_key.assert_awaited_with(KEY1, tpm_limit=None, rpm_limit=7)

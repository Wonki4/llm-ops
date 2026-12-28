"""Admin model access groups: group CRUD through LiteLLM, their order, and who is in them (a real database)."""

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from sqlalchemy import select, text

from app.clients.litellm import get_litellm_client
from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_model_deployment import CustomModelDeployment
from app.db.models.custom_user import GlobalRole
from app.main import app
from app.services.access_group_settings import GroupOrder, group_order, save_default, save_order
from tests.conftest import person, sign_in
from tests.test_group_members import access, people

URL = "/api/admin/access-groups"
ORDER = "/api/admin/access-group-order"
ADMIN = person("ADMIN001", GlobalRole.SUPER_USER)

MODEL_INFO = [
    {"model_name": "glm", "model_info": {"db_model": True, "access_groups": ["reasoning"]}},
    {"model_name": "gpt-oss", "model_info": {"db_model": True, "access_groups": ["reasoning"]}},
    {"model_name": "qwen", "model_info": {"db_model": True, "access_groups": []}},
    {"model_name": "cfg-model", "model_info": {"db_model": False, "access_groups": ["legacy"]}},
    # one model name, a config deployment and a DB deployment: the config one keeps its group
    {"model_name": "mixed", "model_info": {"db_model": False, "access_groups": ["legacy"]}},
    {"model_name": "mixed", "model_info": {"db_model": True}},
]


async def three_people(db):
    """USER001 is in reasoning and has two keys of their own, USER002 has one model, USER003 every model."""
    await people(db, USER001=["reasoning"], USER002=["gpt-oss"], USER003=["all-proxy-models", "reasoning"])
    await db.execute(
        text("""INSERT INTO "LiteLLM_VerificationToken"(token, user_id, team_id)
                VALUES ('a', 'USER001', NULL), ('b', 'USER001', NULL), ('c', 'USER001', 'team-x')""")
    )
    await db.execute(
        text("""INSERT INTO custom_users(user_id, email, display_name)
                VALUES ('USER001', 'u1@example.com', '홍길동'), ('USER002', 'u2@example.com', '김영희')""")
    )
    await db.commit()


def a_litellm():
    litellm = MagicMock(get_model_info=AsyncMock(return_value=MODEL_INFO))
    for name in ("create_access_group", "update_access_group", "delete_access_group", "update_user", "create_user"):
        setattr(litellm, name, AsyncMock(return_value={}))
    return litellm


@pytest.fixture
async def litellm(client, db, servings):
    await three_people(db)
    found = a_litellm()
    sign_in(ADMIN, db)
    app.dependency_overrides[get_litellm_client] = lambda: found
    return found


async def value(db, group, model="glm"):
    db.add(Budget(model=model, scope="group", team_id=group, nanos=10**10, period="1d"))
    await db.commit()


# ─── listing ────────────────────────────────────────────────────────────────


async def test_list_groups_models_and_user_counts(client, litellm):
    resp = await client.get(URL)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    groups = {g["name"]: g for g in data["groups"]}
    assert list(groups) == ["legacy", "reasoning"]
    assert groups["reasoning"] == {
        "name": "reasoning",
        "models": [{"model_name": "glm", "locked": False}, {"model_name": "gpt-oss", "locked": False}],
        "locked": False,
        "user_count": 2,
        "is_default": False,
        "has_limits": False,
    }
    # config deployments carry "legacy": those memberships cannot be edited, the group not deleted
    assert groups["legacy"]["models"] == [
        {"model_name": "cfg-model", "locked": True},
        {"model_name": "mixed", "locked": True},
    ]
    assert groups["legacy"]["locked"] is True and groups["legacy"]["user_count"] == 0
    models = {m["model_name"]: m for m in data["models"]}
    assert models["qwen"] == {"model_name": "qwen", "editable": True, "access_groups": []}
    assert models["cfg-model"]["editable"] is False
    assert models["mixed"] == {"model_name": "mixed", "editable": True, "access_groups": ["legacy"]}


async def test_access_groups_are_super_user_only(client, litellm, db):
    sign_in(person("USER001"), db)
    assert (await client.get(URL)).status_code == 403
    assert (await client.put(ORDER, json={"names": ["reasoning"]})).status_code == 403
    assert (await client.post(f"{URL}/reasoning/users", json={"user_ids": ["user009"]})).status_code == 403


async def names(client):
    return [group["name"] for group in (await client.get(URL)).json()["groups"]]


async def test_groups_come_in_their_order_and_the_one_for_everybody_last(client, litellm, db):
    assert await names(client) == ["legacy", "reasoning"]
    await save_order(db, ["reasoning", "legacy"], "ADMIN")
    assert await names(client) == ["reasoning", "legacy"]
    await save_default(db, "reasoning", "ADMIN")
    await value(db, "legacy")
    groups = (await client.get(URL)).json()["groups"]
    assert [(g["name"], g["is_default"], g["has_limits"]) for g in groups] == [
        ("legacy", False, True),
        ("reasoning", True, False),
    ]


async def test_a_group_litellm_lost_is_listed_until_it_is_deleted(client, litellm, db):
    await value(db, "lost")
    await save_order(db, ["lost", "empty"], "ADMIN")
    await people(db, KIM=["lost"])
    first = (await client.get(URL)).json()["groups"][0]
    assert first == {
        "name": "lost",
        "models": [],
        "locked": False,
        "user_count": 1,
        "is_default": False,
        "has_limits": True,
    }
    assert (await client.get(f"{URL}/lost/users")).json()["total"] == 1
    assert (await names(client))[1] == "empty"
    assert (await client.delete(f"{URL}/empty")).status_code == 200
    assert "empty" not in await names(client)


async def test_saving_the_order(client, litellm, db):
    for group in ("a", "b", "c"):
        await value(db, group)
    await save_default(db, "b", "ADMIN")
    sent = ["b", "c", "gone", "reasoning", "c"]
    resp = await client.put(ORDER, json={"names": sent})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"names": ["c", "reasoning", "a", "legacy", "b"]}
    assert await names(client) == ["c", "reasoning", "a", "legacy", "b"]
    await save_default(db, None, "ADMIN")
    assert (await names(client))[0] == "c", "the place of the default group is not saved"


async def test_group_members(client, litellm):
    resp = await client.get(f"{URL}/reasoning/users")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert (data["group"], data["total"], data["page"], data["page_size"]) == ("reasoning", 2, 1, 50)
    assert data["users"] == [
        {
            "user_id": "USER001",
            "display_name": "홍길동",
            "email": "u1@example.com",
            "logged_in": True,
            "personal_access": "custom",
            "personal_key_count": 2,
        },
        {
            "user_id": "USER003",
            "display_name": None,
            "email": None,
            "logged_in": False,
            "personal_access": "all",
            "personal_key_count": 0,
        },
    ]


async def test_users_who_can_call_a_model(client, litellm):
    resp = await client.get(f"{URL}/model-users", params={"model": "gpt-oss"})
    assert resp.status_code == 200, resp.text
    via = {u["user_id"]: u["via"] for u in resp.json()["users"]}
    assert via == {"USER001": ["reasoning"], "USER002": ["direct"], "USER003": ["all", "reasoning"]}


@pytest.mark.parametrize("path", ["reasoning/users?", "model-users?model=glm&"])
async def test_people_come_in_pages_and_a_search_looks_at_all_of_them(client, litellm, db, path):
    await people(db, **{f"P{i:03}": ["reasoning"] for i in range(120)})
    third = (await client.get(f"{URL}/{path}page=3")).json()
    assert third["total"] == 122 and len(third["users"]) == 22
    assert [u["user_id"] for u in third["users"]][-2:] == ["USER001", "USER003"]
    found = (await client.get(f"{URL}/{path}search=길동")).json()
    assert found["total"] == 1 and found["users"][0]["user_id"] == "USER001"
    assert (await client.get(f"{URL}/{path}page_size=1000")).status_code == 422


# ─── group CRUD ─────────────────────────────────────────────────────────────


async def test_create_group(client, litellm):
    resp = await client.post(URL, json={"name": "vision", "model_names": ["qwen", "mixed"]})
    assert resp.status_code == 200, resp.text
    litellm.create_access_group.assert_awaited_once_with("vision", ["qwen", "mixed"])


async def test_a_new_group_comes_after_the_others_and_before_the_one_for_everybody(client, litellm, db):
    await save_default(db, "legacy", "ADMIN")
    await value(db, "zeta")
    await client.post(URL, json={"name": "alpha", "model_names": ["qwen"]})
    assert await group_order(db) == GroupOrder(("reasoning", "zeta", "alpha"), "legacy")


async def test_a_group_litellm_lost_gets_models_again_and_is_not_made_twice(client, litellm, db):
    await value(db, "lost")
    twice = await client.post(URL, json={"name": "lost", "model_names": ["qwen"]})
    assert twice.status_code == 409 and "already exists" in twice.text
    resp = await client.put(f"{URL}/lost", json={"model_names": ["qwen"]})
    assert resp.status_code == 200, resp.text
    litellm.create_access_group.assert_awaited_once_with("lost", ["qwen"])


@pytest.mark.parametrize(
    "body, status, match",
    [
        ({"name": "reasoning", "model_names": ["qwen"]}, 409, "already exists"),
        ({"name": "glm", "model_names": ["qwen"]}, 400, "model"),
        ({"name": "has space", "model_names": ["qwen"]}, 400, "group name"),
        ({"name": "vision", "model_names": []}, 400, "at least one"),
        ({"name": "vision", "model_names": ["cfg-model"]}, 400, "cfg-model"),
        ({"name": "vision", "model_names": ["nope"]}, 400, "nope"),
    ],
)
async def test_create_group_rejects(client, litellm, body, status, match):
    resp = await client.post(URL, json=body)
    assert resp.status_code == status and match in resp.text, resp.text
    litellm.create_access_group.assert_not_awaited()


async def test_update_group_models(client, litellm):
    resp = await client.put(f"{URL}/reasoning", json={"model_names": ["glm", "qwen"]})
    assert resp.status_code == 200, resp.text
    litellm.update_access_group.assert_awaited_once_with("reasoning", ["glm", "qwen"])


async def test_config_only_group_gets_db_models_through_create(client, litellm):
    """LiteLLM only knows groups on DB models, so a group carried by config models alone
    is "new" to /access_group: adding DB models goes through create, the locked ones stay."""
    resp = await client.put(f"{URL}/legacy", json={"model_names": ["cfg-model", "mixed", "qwen"]})
    assert resp.status_code == 200, resp.text
    litellm.create_access_group.assert_awaited_once_with("legacy", ["mixed", "qwen"])
    litellm.update_access_group.assert_not_awaited()


@pytest.mark.parametrize(
    "group, models, status, match",
    [
        ("nope", ["glm"], 404, "not found"),
        ("legacy", ["mixed"], 400, "cfg-model"),  # a config model cannot leave
        ("reasoning", [], 400, "at least one"),
        ("reasoning", ["cfg-model"], 400, "cfg-model"),
    ],
)
async def test_update_group_rejects(client, litellm, group, models, status, match):
    resp = await client.put(f"{URL}/{group}", json={"model_names": models})
    assert resp.status_code == status and match in resp.text, resp.text
    litellm.update_access_group.assert_not_awaited()
    litellm.create_access_group.assert_not_awaited()


async def test_delete_group_revokes_it_from_users(client, litellm, db):
    resp = await client.delete(f"{URL}/reasoning")
    assert resp.status_code == 200, resp.text
    litellm.delete_access_group.assert_awaited_once_with("reasoning")
    assert resp.json() == {"name": "reasoning", "revoked_users": 2}
    assert await access(db) == {
        "USER001": ["no-default-models"],
        "USER002": ["gpt-oss"],
        "USER003": ["all-proxy-models"],
    }


async def test_a_deleted_group_leaves_no_values_and_no_place(client, litellm, db):
    await value(db, "reasoning")
    await value(db, "legacy")
    await save_order(db, ["reasoning", "legacy"], "ADMIN")
    assert (await client.delete(f"{URL}/reasoning")).status_code == 200
    assert await group_order(db) == GroupOrder(("legacy",), None)
    assert [row.team_id for row in await db.scalars(select(Budget))] == ["legacy"]


async def out_of_litellm(db, **groups):
    """Deployments without an entry: each keeps the groups that its next entry gets."""
    fields = {"namespace": "prod", "image": "i", "model_path": "/m", "ingress_host": "h"}
    for name, kept in groups.items():
        db.add(CustomModelDeployment(model_name=name, litellm_access_groups=kept, **fields))
    await db.commit()


async def groups_for_later(db):
    rows = await db.execute(select(CustomModelDeployment.model_name, CustomModelDeployment.litellm_access_groups))
    return dict(rows.tuples().all())


async def test_a_deleted_group_does_not_come_back_with_a_model_that_is_out_of_litellm(client, litellm, servings):
    await out_of_litellm(servings, a=["reasoning", "legacy"], b=["legacy"], c=None)
    assert (await client.delete(f"{URL}/reasoning")).status_code == 200
    assert await groups_for_later(servings) == {"a": ["legacy"], "b": ["legacy"], "c": None}


async def test_a_model_taken_out_of_a_group_does_not_come_back_with_its_other_deployment(client, litellm, servings):
    """Two deployments are called glm and one of them has no entry now. A model that only is not in LiteLLM was not
    on the admin's list, so nobody took it out."""
    await out_of_litellm(servings, first=["reasoning", "legacy"], away=["reasoning"])
    await servings.execute(
        text("UPDATE custom_model_deployment SET litellm_model_name = 'glm' WHERE model_name = 'first'")
    )
    await servings.commit()
    assert (await client.put(f"{URL}/reasoning", json={"model_names": ["gpt-oss", "qwen"]})).status_code == 200
    assert await groups_for_later(servings) == {"first": ["legacy"], "away": ["reasoning"]}


async def test_a_change_that_litellm_refused_keeps_the_groups_for_later(client, litellm, servings):
    await out_of_litellm(servings, glm=["reasoning"])
    refused = httpx.Response(400, json={"detail": "no"}, request=httpx.Request("PUT", "http://litellm"))
    litellm.update_access_group.side_effect = httpx.HTTPStatusError("no", request=refused.request, response=refused)
    assert (await client.put(f"{URL}/reasoning", json={"model_names": ["gpt-oss"]})).status_code == 502
    assert await groups_for_later(servings) == {"glm": ["reasoning"]}


async def test_a_new_group_starts_without_the_models_of_an_earlier_one_of_that_name(client, litellm, servings):
    await out_of_litellm(servings, away=["fresh", "legacy"])
    assert (await client.post(URL, json={"name": "fresh", "model_names": ["glm"]})).status_code == 200
    assert await groups_for_later(servings) == {"away": ["legacy"]}


async def test_a_group_litellm_lost_is_deleted_without_asking_it(client, litellm, db):
    await value(db, "lost")
    await people(db, KIM=["lost", "glm"])
    resp = await client.delete(f"{URL}/lost")
    assert resp.status_code == 200 and resp.json()["revoked_users"] == 1, resp.text
    litellm.delete_access_group.assert_not_awaited()
    assert (await access(db))["KIM"] == ["glm"] and "lost" not in await names(client)


async def test_deleting_goes_on_where_it_broke_off(client, litellm, db, monkeypatch):
    """LiteLLM deleted the group, but people still have its name: they would be in a new group of that name."""
    monkeypatch.setattr("app.api.access_groups.remove", AsyncMock(side_effect=RuntimeError("connection lost")))
    with pytest.raises(RuntimeError):
        await client.delete(f"{URL}/reasoning")
    monkeypatch.undo()
    litellm.get_model_info.return_value = [row for row in MODEL_INFO if row["model_name"] not in ("glm", "gpt-oss")]
    left = next(group for group in (await client.get(URL)).json()["groups"] if group["name"] == "reasoning")
    assert (left["models"], left["user_count"]) == ([], 2), "an admin has to see it to delete it again"
    resp = await client.delete(f"{URL}/reasoning")
    assert resp.status_code == 200 and resp.json()["revoked_users"] == 2, resp.text
    litellm.delete_access_group.assert_awaited_once()
    assert (await access(db))["USER001"] == ["no-default-models"]
    assert (await client.delete(f"{URL}/reasoning")).status_code == 404


@pytest.mark.parametrize("name", ["all-proxy-models", "no-default-models", "gpt-oss", "old-model"])
async def test_what_people_were_given_is_no_group_to_delete(client, litellm, db, name):
    await people(db, KIM=["no-default-models"], LEE=["old-model"])
    before = await access(db)
    assert (await client.delete(f"{URL}/{name}")).status_code == 404
    assert await access(db) == before


async def test_the_group_for_everybody_is_not_deleted(client, litellm, db):
    await save_default(db, "reasoning", "ADMIN")
    resp = await client.delete(f"{URL}/reasoning")
    assert resp.status_code == 409 and "everyone" in resp.text and "another" in resp.text
    litellm.delete_access_group.assert_not_awaited()
    assert (await access(db))["USER001"] == ["reasoning"]


async def test_a_group_litellm_does_not_delete_keeps_its_people_and_values(client, litellm, db):
    await value(db, "reasoning")
    refusal = httpx.Response(400, json={"detail": {"error": "no"}}, request=httpx.Request("DELETE", "http://litellm"))
    litellm.delete_access_group.side_effect = httpx.HTTPStatusError("400", request=refusal.request, response=refusal)
    assert (await client.delete(f"{URL}/reasoning")).status_code == 502
    assert (await access(db))["USER001"] == ["reasoning"] and len(list(await db.scalars(select(Budget)))) == 1


async def test_group_on_config_models_cannot_be_deleted(client, litellm):
    resp = await client.delete(f"{URL}/legacy")
    assert resp.status_code == 409 and "config" in resp.text
    litellm.delete_access_group.assert_not_awaited()


# ─── user grants ────────────────────────────────────────────────────────────


async def test_add_users_dry_run_classifies_without_writing(client, litellm, db):
    ids = ["user001", "user002", " user002 ", "user009", "홍길동", ""]
    resp = await client.post(f"{URL}/reasoning/users", json={"user_ids": ids, "dry_run": True})
    assert resp.status_code == 200, resp.text
    assert resp.json()["results"] == [
        {"input": "user001", "user_id": "USER001", "status": "already", "logged_in": True, "display_name": "홍길동"},
        {"input": "user002", "user_id": "USER002", "status": "added", "logged_in": True, "display_name": "김영희"},
        {"input": "user009", "user_id": "USER009", "status": "pregranted", "logged_in": False, "display_name": None},
        {"input": "홍길동", "user_id": None, "status": "invalid", "logged_in": False, "display_name": None},
    ]
    assert await access(db) == {
        "USER001": ["reasoning"],
        "USER002": ["gpt-oss"],
        "USER003": ["all-proxy-models", "reasoning"],
    }


async def test_add_users_writes_grants_and_pregrants_new_users(client, litellm, db):
    sent = {"user_ids": ["user001", "user002", "user009", "user002"]}
    resp = await client.post(f"{URL}/reasoning/users", json=sent)
    assert resp.status_code == 200, resp.text
    assert [r["status"] for r in resp.json()["results"]] == ["already", "added", "pregranted"]
    now = await access(db)
    assert now["USER002"] == ["gpt-oss", "reasoning"] and now["USER009"] == ["reasoning"]
    again = await client.post(f"{URL}/reasoning/users", json=sent)
    assert {r["status"] for r in again.json()["results"]} == {"already"}


async def test_who_signed_in_without_a_row_in_litellm_gets_one_with_the_email(client, litellm, db):
    await db.execute(text("INSERT INTO custom_users(user_id, email) VALUES ('USER009', 'u9@example.com')"))
    await client.post(f"{URL}/reasoning/users", json={"user_ids": ["user009"]})
    row = (await db.execute(text('SELECT * FROM "LiteLLM_UserTable" WHERE user_id = \'USER009\''))).one()
    assert (row.user_email, row.metadata) == ("u9@example.com", {"portal_pregrant": True})


async def test_add_users_reports_who_was_not_written(client, litellm, db):
    await db.execute(text("""ALTER TABLE "LiteLLM_UserTable" ADD CHECK (models <> '{gpt-oss,reasoning}')"""))
    await db.commit()
    resp = await client.post(f"{URL}/reasoning/users", json={"user_ids": ["user001", "user002"]})
    assert resp.status_code == 200, resp.text
    assert [r["status"] for r in resp.json()["results"]] == ["already", "error"]


async def test_add_users_to_unknown_group(client, litellm):
    resp = await client.post(f"{URL}/nope/users", json={"user_ids": ["user001"]})
    assert resp.status_code == 404


async def test_remove_users(client, litellm, db):
    sent = {"user_ids": ["user001", "user002", "홍길동"]}
    dry = await client.post(f"{URL}/reasoning/users/remove", json=sent | {"dry_run": True})
    assert (await access(db))["USER001"] == ["reasoning"]
    resp = await client.post(f"{URL}/reasoning/users/remove", json=sent)
    assert resp.status_code == 200, resp.text
    assert [r["status"] for r in resp.json()["results"]] == ["removed", "not_member", "invalid"]
    assert dry.json()["results"] == resp.json()["results"]
    assert (await access(db))["USER001"] == ["no-default-models"]


async def test_remove_users_says_who_is_left_without_personal_keys(client, litellm, db):
    more = [("ONE", ["reasoning"]), ("TWO", ["reasoning", "standard"]), ("MODEL", ["reasoning", "glm-5"])]
    more += [("ALL", ["reasoning", "all-proxy-models"]), ("MARK", ["reasoning", "no-default-models", ""])]
    for user_id, models in more:
        await db.execute(
            text('INSERT INTO "LiteLLM_UserTable"(user_id, models) VALUES (:u, :m)'), {"u": user_id, "m": models}
        )
    await db.commit()
    sent = {"user_ids": [*(user_id for user_id, _ in more), "USER002", "홍길동"]}
    keeps = {"ONE": False, "TWO": True, "MODEL": True, "ALL": True, "MARK": False, "USER002": None, "홍길동": None}
    for dry_run in (True, False):
        resp = await client.post(f"{URL}/reasoning/users/remove", json=sent | {"dry_run": dry_run})
        assert {r["input"]: r["keeps_access"] for r in resp.json()["results"]} == keeps


async def test_remove_users_reports_who_was_not_written(client, litellm, db):
    await db.execute(text("""ALTER TABLE "LiteLLM_UserTable" ADD CHECK (models <> '{no-default-models}')"""))
    await db.commit()
    resp = await client.post(f"{URL}/reasoning/users/remove", json={"user_ids": ["user001"]})
    assert [r["status"] for r in resp.json()["results"]] == ["error"]

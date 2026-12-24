"""One access group for everybody: given to the people there are, and at the first login."""

import pytest
from sqlalchemy import text

from app.services.access_group_settings import group_order, save_default, save_order
from app.services.group_members import Everyone, count_everyone, give_everyone, remove
from app.services.user_provisioning import auto_provision_user
from tests.conftest import person, sign_in
from tests.test_access_groups_api import litellm  # noqa: F401
from tests.test_group_members import access, commits, people  # noqa: F401

URL = "/api/admin/default-access-group"
GROUP = "reasoning"

HERE = {
    "NULL": None,
    "EMPTY": [],
    "MODEL": ["deepseek-v3"],
    "HAS_IT": [GROUP],
    "ALL": ["all-proxy-models"],
    "NONE": ["no-default-models"],
    "OUTSIDE": [],
    "OUTSIDE_NULL": None,
    "KEY_AND_MODEL": ["deepseek-v3"],
    "TEAM_KEY": [],
    "default_user_id": [],
}
AFTER = HERE | {
    "NULL": [GROUP],
    "EMPTY": [GROUP],
    "MODEL": ["deepseek-v3", GROUP],
    "KEY_AND_MODEL": ["deepseek-v3", GROUP],
    "TEAM_KEY": [GROUP],
}


async def key(db, user_id, team_id=None):
    await db.execute(
        text('INSERT INTO "LiteLLM_VerificationToken"(token, user_id, team_id) VALUES (:id, :id, :team)'),
        {"id": user_id, "team": team_id},
    )


@pytest.fixture
async def everybody(db):
    """Somebody of each kind. OUTSIDE and OUTSIDE_NULL can call every model with the key they have."""
    await people(db, **HERE)
    for user_id in ("OUTSIDE", "OUTSIDE_NULL", "KEY_AND_MODEL", None):
        await key(db, user_id)
    await key(db, "TEAM_KEY", "team-x")
    await db.commit()
    return db


# ─── Everybody there is ───────────────────────────────────────


async def test_who_gets_it_and_who_is_left_alone(everybody):
    assert await count_everyone(everybody, GROUP) == Everyone(gives=5, has_it=1, has_all=1, has_none=1, outside_keys=2)
    assert await give_everyone(everybody, GROUP) == 5
    assert await access(everybody) == AFTER
    assert await count_everyone(everybody, GROUP) == Everyone(gives=0, has_it=6, has_all=1, has_none=1, outside_keys=2)
    assert await give_everyone(everybody, GROUP) == 0


async def test_many_people_get_it_in_steps(db, commits):  # noqa: F811
    many = """INSERT INTO "LiteLLM_UserTable"(user_id) SELECT 'U' || i FROM generate_series(1, 12000) i"""
    await db.execute(text(many))
    assert await give_everyone(db, GROUP) == 12_000
    assert len(commits) == 4, "three steps with people and one that finds nobody"


# ─── Choosing it ──────────────────────────────────────────────


async def test_nobody_gets_anything_until_a_group_is_chosen(client, litellm, everybody):  # noqa: F811
    assert (await client.get(URL)).json() == {"group": None}
    preview = await client.get(f"{URL}/preview", params={"group": GROUP})
    # USER001 and USER003 have it, USER002 has one model
    assert preview.json() == {"gives": 6, "has_it": 3, "has_all": 1, "has_none": 1, "outside_keys": 2}
    assert await access(everybody) == HERE | {
        "USER001": [GROUP],
        "USER002": ["gpt-oss"],
        "USER003": ["all-proxy-models", GROUP],
    }


async def test_choosing_gives_it_only_when_asked_to(client, litellm, everybody):  # noqa: F811
    before = await access(everybody)
    chosen = await client.put(URL, json={"group": GROUP, "give_now": False})
    assert chosen.status_code == 200 and chosen.json() == {"group": GROUP, "given": 0}, chosen.text
    assert (await client.get(URL)).json() == {"group": GROUP} and await access(everybody) == before
    assert (await client.put(URL, json={"group": GROUP, "give_now": True})).json() == {"group": GROUP, "given": 6}
    assert (await access(everybody)) == before | AFTER | {"USER002": ["gpt-oss", GROUP]}


async def test_who_was_taken_out_stays_out_until_it_is_given_again(client, litellm, everybody):  # noqa: F811
    await client.put(URL, json={"group": GROUP, "give_now": True})
    await remove(everybody, GROUP, ["MODEL", "EMPTY"])
    assert (await client.put(URL, json={"group": GROUP})).json()["given"] == 0
    # Without anything left EMPTY has no access now, which is what an admin wanted.
    assert (await client.put(URL, json={"group": GROUP, "give_now": True})).json()["given"] == 1
    now = await access(everybody)
    assert now["MODEL"] == ["deepseek-v3", GROUP] and now["EMPTY"] == ["no-default-models"]


async def test_another_group_is_only_added_and_none_stops_giving(client, litellm, everybody):  # noqa: F811
    await save_order(everybody, ["legacy"], "ADMIN")
    await client.put(URL, json={"group": GROUP, "give_now": True})
    await client.put(URL, json={"group": "legacy", "give_now": True})
    assert (await access(everybody))["NULL"] == [GROUP, "legacy"]
    before = await access(everybody)
    assert (await client.put(URL, json={"group": None, "give_now": True})).json() == {"group": None, "given": 0}
    assert (await group_order(everybody)).default is None and await access(everybody) == before


async def test_only_a_super_user_chooses_a_group_there_is(client, litellm, everybody):  # noqa: F811
    assert (await client.put(URL, json={"group": "nope"})).status_code == 404
    assert (await client.get(f"{URL}/preview", params={"group": "nope"})).status_code == 404
    assert (await client.get(URL)).json() == {"group": None}
    sign_in(person("USER001"), everybody)
    for answer in (
        await client.get(URL),
        await client.get(f"{URL}/preview", params={"group": GROUP}),
        await client.put(URL, json={"group": GROUP}),
    ):
        assert answer.status_code == 403


async def test_a_group_without_models_is_not_given_to_everyone(client, litellm, everybody):  # noqa: F811
    """Who has only that group can call nothing, and has a group nobody can use."""
    before = await access(everybody)
    await save_order(everybody, ["empty"], "ADMIN")
    for answer in (
        await client.get(f"{URL}/preview", params={"group": "empty"}),
        await client.put(URL, json={"group": "empty", "give_now": True}),
    ):
        assert answer.status_code == 400 and "has no models" in answer.text, answer.text
    assert (await client.get(URL)).json() == {"group": None} and await access(everybody) == before
    # One that lost its models later stays chosen until an admin chooses again.
    await save_default(everybody, "empty", "ADMIN")
    assert (await client.put(URL, json={"group": "empty", "give_now": True})).status_code == 400
    assert (await client.put(URL, json={"group": None})).status_code == 200


async def test_the_choice_is_kept_when_giving_breaks_off(client, litellm, everybody, monkeypatch):  # noqa: F811
    async def broken(*_):
        raise RuntimeError("connection lost")

    monkeypatch.setattr("app.api.default_access_group.give_everyone", broken)
    with pytest.raises(RuntimeError):
        await client.put(URL, json={"group": GROUP, "give_now": True})
    await everybody.rollback()
    assert (await client.get(URL)).json() == {"group": GROUP}


# ─── The first login ──────────────────────────────────────────


async def first_login(db, user_id):
    await auto_provision_user(db, db, user_id, f"{user_id.lower()}@example.com")
    return (await access(db))[user_id]


async def test_a_first_login_gets_the_group(db):
    assert await first_login(db, "KIM") is None
    await save_default(db, GROUP, "ADMIN")
    assert await first_login(db, "LEE") == [GROUP]
    assert await first_login(db, "KIM") is None, "not the first login of KIM"


@pytest.mark.parametrize(
    ("ahead", "then"),
    [
        (["glm"], ["glm", GROUP]),
        ([GROUP], [GROUP]),
        (["all-proxy-models"], ["all-proxy-models"]),
        (["no-default-models"], ["no-default-models"]),
    ],
)
async def test_who_was_granted_something_ahead_gets_it_beside_that(db, ahead, then):
    await save_default(db, GROUP, "ADMIN")
    await people(db, KIM=ahead)
    await db.execute(text("""UPDATE "LiteLLM_UserTable" SET metadata = '{"portal_pregrant": true}'"""))
    assert await first_login(db, "KIM") == then
    assert await db.scalar(text('SELECT metadata FROM "LiteLLM_UserTable"')) == {}


async def test_a_key_made_outside_keeps_what_it_can_call(db):
    await save_default(db, GROUP, "ADMIN")
    await key(db, "KIM")
    assert await first_login(db, "KIM") is None

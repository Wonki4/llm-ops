"""TPM and RPM of personal keys that only the gateway counts: what is emptied in LiteLLM, and filled again."""

import hashlib
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.clients.litellm import get_litellm_client
from app.db.models.custom_user import GlobalRole
from app.main import app
from app.services import personal_key_rates, portal_keys
from app.services.model_budgets import Subject
from app.services.personal_key_rates import count_in_both, only_in_gateway, read_status
from app.services.portal_keys import issue_portal_key
from tests.conftest import KEY1, KEY3, person, sign_in
from tests.test_subject_limits import PERSON, TEAM, limit, limits, litellm, save, table  # noqa: F401

EVERYONE, OF_KEYS = Subject("user"), Subject("key")
PATH = "/api/admin/limits/personal-keys"
SET = (100_000, 1000)  # what the portal puts into a new key unless its settings say something else
NONE = (None, None)
SYSTEM = "9" * 64


def key(n):
    return f"{n:064x}"


async def add_key(db, token, user="HONG", tpm=100_000, rpm=1000, team=None, alias=None):
    values = {"token": token, "user": user, "tpm": tpm, "rpm": rpm, "team": team, "alias": alias or token[-3:]}
    await db.execute(
        text(
            'INSERT INTO "LiteLLM_VerificationToken"(token, key_alias, user_id, team_id, tpm_limit, rpm_limit) '
            "VALUES (:token, :alias, :user, :team, :tpm, :rpm)"
        ),
        values,
    )
    await db.commit()


async def in_litellm(db, table_="LiteLLM_VerificationToken", name="token"):
    return {r[0]: tuple(r)[1:] for r in await db.execute(text(f'SELECT {name}, tpm_limit, rpm_limit FROM "{table_}"'))}


async def written_down(db):
    return {
        r[0]: tuple(r)[1:] for r in await db.execute(text("SELECT key_hash, tpm, rpm FROM custom_personal_key_rate"))
    }


async def counts(db):
    found = await read_status(db, db)
    return found["only_gateway"], found["same"], found["other"], found["emptied"]


@pytest.fixture(autouse=True)
async def keys(db):
    """Two keys as the portal makes them, and one of every other kind. The default holds everybody."""
    await db.execute(text('DELETE FROM "LiteLLM_VerificationToken"'))
    await limit(db, EVERYONE, "*", *SET)
    for n in (1, 2):
        await add_key(db, key(n))
    await add_key(db, key(3), "KIM", 5000, 1000)
    await add_key(db, key(4), "KIM", None, None)
    await add_key(db, key(5), "KIM", 100_000, None)
    await add_key(db, KEY1, team="team-x")
    await add_key(db, SYSTEM, None)
    await add_key(db, KEY3, "KIM")
    await limit(db, Subject("key", key_hash=KEY3), "*", *SET)


KEPT = {key(3): (5000, 1000), key(4): NONE, key(5): (100_000, None), KEY1: SET, SYSTEM: SET, KEY3: SET}


# ─── Emptying ─────────────────────────────────────────────────


async def test_only_what_the_portal_itself_put_there_is_emptied(db):
    assert await counts(db) == (False, 2, 3, 0)
    await only_in_gateway(db, db, by="ADMIN")
    assert await in_litellm(db) == KEPT | {key(1): NONE, key(2): NONE}
    assert await written_down(db) == {key(1): SET, key(2): SET}
    assert await counts(db) == (True, 0, 3, 2)


async def test_the_values_are_those_of_the_settings(db):
    await db.execute(text("INSERT INTO custom_portal_settings(key, value) VALUES ('default_tpm_limit', '5000')"))
    assert await counts(db) == (False, 1, 4, 0)
    await only_in_gateway(db, db, by="ADMIN")
    assert await written_down(db) == {key(3): (5000, 1000)}


@pytest.mark.parametrize("default", [NONE, (100_000, None), (None, 1000)])
async def test_everybody_must_be_held_by_the_gateway_first(db, default):
    await db.execute(text("DELETE FROM custom_model_rate_limit WHERE scope = 'user'"))
    if default != NONE:
        await limit(db, EVERYONE, "*", *default)
    with pytest.raises(HTTPException) as refused:
        await only_in_gateway(db, db, by="ADMIN")
    assert refused.value.status_code == 409
    assert await counts(db) == (False, 2, 3, 0)


async def test_many_keys_are_emptied_in_parts(db, monkeypatch):
    monkeypatch.setattr(personal_key_rates, "_PART", 2)
    for n in range(10, 15):
        await add_key(db, key(n))
    await only_in_gateway(db, db, by="ADMIN")
    assert await counts(db) == (True, 0, 3, 7)


async def test_the_rest_follows_when_it_stopped_half_way(db, monkeypatch):
    monkeypatch.setattr(personal_key_rates, "_PART", 2)
    for n in range(10, 13):
        await add_key(db, key(n))
    empty, calls = personal_key_rates._empty, []

    async def stops(*args):
        calls.append(args)
        if len(calls) == 2:
            raise RuntimeError("stopped")
        await empty(*args)

    monkeypatch.setattr(personal_key_rates, "_empty", stops)
    with pytest.raises(RuntimeError):
        await only_in_gateway(db, db, by="ADMIN")
    assert await counts(db) == (True, 3, 3, 4), "two are written down that were not emptied"
    monkeypatch.setattr(personal_key_rates, "_empty", empty)
    await only_in_gateway(db, db, by="ADMIN")
    assert await counts(db) == (True, 0, 3, 5)
    await count_in_both(db, db, by="ADMIN")
    assert await in_litellm(db) == KEPT | {key(n): SET for n in (1, 2, 10, 11, 12)}


async def test_a_key_that_is_changed_meanwhile_keeps_the_change(db, monkeypatch):
    write_down = personal_key_rates.write_down

    async def then_changed(*args):
        await write_down(*args)
        await db.execute(
            text('UPDATE "LiteLLM_VerificationToken" SET rpm_limit = 7 WHERE token = :key'), {"key": key(1)}
        )

    monkeypatch.setattr(personal_key_rates, "write_down", then_changed)
    await only_in_gateway(db, db, by="ADMIN")
    assert (await in_litellm(db))[key(1)] == (100_000, 7)
    await count_in_both(db, db, by="ADMIN")
    assert (await in_litellm(db))[key(1)] == (100_000, 7)


# ─── People ───────────────────────────────────────────────────


@pytest.fixture
async def people(db):
    """SAME has it in both, ELSE another in LiteLLM, OLD only there, NEW only here, FREE no limit of their own."""
    for user_id, *rate in (("SAME", 50, 5), ("ELSE", 60, 6), ("OLD", 70, 7), ("NEW", None, None), ("FREE", None, None)):
        row = {"id": user_id, "tpm": rate[0], "rpm": rate[1]}
        await db.execute(
            text('INSERT INTO "LiteLLM_UserTable"(user_id, tpm_limit, rpm_limit) VALUES (:id, :tpm, :rpm)'), row
        )
    for user_id, *rate in (("SAME", 50, 5), ("ELSE", 50, 5), ("NEW", 50, None), ("FREE", None, None)):
        await limit(db, Subject("user", user_id=user_id), "*", *rate)
    await limit(db, Subject("user", user_id="OLD"), "glm-5", 70, 7)


async def of_people(db):
    return await in_litellm(db, "LiteLLM_UserTable", "user_id")


async def test_a_total_of_a_person_that_is_in_both_stays_only_here(db, people):
    await only_in_gateway(db, db, by="ADMIN")
    assert await of_people(db) == {"SAME": NONE, "ELSE": (60, 6), "OLD": (70, 7), "NEW": NONE, "FREE": NONE}
    await count_in_both(db, db, by="ADMIN")
    assert await of_people(db) == {"SAME": (50, 5), "ELSE": (60, 6), "OLD": (70, 7), "NEW": (50, None), "FREE": NONE}


async def test_a_total_that_is_saved_goes_to_both_or_only_here(db, litellm, monkeypatch):  # noqa: F811
    from app.services import litellm_totals

    written = AsyncMock()
    monkeypatch.setattr(litellm_totals, "write_user_row", written)
    await db.execute(text("""INSERT INTO "LiteLLM_UserTable"(user_id) VALUES ('HONG')"""))
    await save(db, litellm, PERSON, {"model": "*", "tpm": 9, "rpm": 9})
    assert written.await_args.args[-1] == {"tpm_limit": 9, "rpm_limit": 9}
    await only_in_gateway(db, db, by="ADMIN")
    written.reset_mock()
    await save(db, litellm, PERSON, {"model": "*", "tpm": 8, "rpm": 8})
    await save(db, litellm, PERSON, {"model": "*", "reset": True})
    written.assert_not_awaited()
    await db.execute(text('UPDATE "LiteLLM_UserTable" SET tpm_limit = 3'))
    await save(db, litellm, PERSON, {"model": "*", "tpm": 7, "rpm": 7})
    assert written.await_args.args[-1] == {"tpm_limit": None, "rpm_limit": None}, (
        "one that is left there would hold too"
    )
    assert (await limits(db))["user", "", "HONG", "*"] == (7, 7)


async def test_the_old_way_to_set_a_total_does_not_bring_it_back(client, db):
    await db.execute(text("INSERT INTO custom_users(user_id, email) VALUES ('HONG', 'h@example.com')"))
    await db.execute(text("""INSERT INTO "LiteLLM_UserTable"(user_id, tpm_limit) VALUES ('HONG', 5)"""))
    api = AsyncMock()
    sign_in(person("ADMIN", GlobalRole.SUPER_USER), db)
    app.dependency_overrides[get_litellm_client] = lambda: api
    await only_in_gateway(db, db, by="ADMIN")
    body = {"access": "all", "tpm_limit": 40, "rpm_limit": 4}
    answer = await client.patch("/api/admin/users/HONG/personal-access", json=body)
    assert (answer.status_code, answer.json()["tpm_limit"]) == (200, 40)
    assert (await of_people(db))["HONG"] == NONE
    assert "tpm_limit" not in api.update_user.await_args.kwargs
    assert (await limits(db))["user", "", "HONG", "*"] == (40, 4)


async def test_it_holds_somebody_whose_group_has_no_limit(client, db):
    """LiteLLM does not get it then, so it must not be left out here either."""
    await db.execute(text("INSERT INTO custom_users(user_id, email) VALUES ('HONG', 'h@example.com')"))
    await limit(db, Subject("group", "vip"), "*")
    api = AsyncMock()
    api.get_model_info.return_value = [{"model_name": "A", "model_info": {"id": "a", "access_groups": ["vip"]}}]
    sign_in(person("ADMIN", GlobalRole.SUPER_USER), db)
    app.dependency_overrides[get_litellm_client] = lambda: api
    body = {"access": "custom", "models": ["vip"], "tpm_limit": 40, "rpm_limit": None}
    assert (await client.patch("/api/admin/users/HONG/personal-access", json=body)).status_code == 200
    assert ("user", "", "HONG", "*") not in await limits(db), "LiteLLM holds it"
    await only_in_gateway(db, db, by="ADMIN")
    assert (await client.patch("/api/admin/users/HONG/personal-access", json=body)).status_code == 200
    assert (await limits(db))["user", "", "HONG", "*"] == (40, None)


# ─── The default that holds everybody ─────────────────────────


async def test_the_default_cannot_go_while_nothing_else_counts(db, litellm):  # noqa: F811
    await only_in_gateway(db, db, by="ADMIN")
    for change in ({"reset": True}, {"tpm": None, "rpm": 5}, {"tpm": 5, "rpm": None}):
        with pytest.raises(HTTPException) as refused:
            await save(db, litellm, EVERYONE, {"model": "*"} | change)
        assert refused.value.status_code == 409
    await save(db, litellm, EVERYONE, {"model": "*", "tpm": 7, "rpm": 8}, {"model": "qwen", "tpm": None, "rpm": None})
    await save(db, litellm, EVERYONE, {"model": "*", "budget": 5})
    assert (await limits(db))["user", "", "", "*"] == (7, 8)
    await save(db, litellm, TEAM, {"model": "*", "tpm": None, "rpm": None})
    await count_in_both(db, db, by="ADMIN")
    await save(db, litellm, EVERYONE, {"model": "*", "reset": True})
    assert ("user", "", "", "*") not in await limits(db)


# ─── New keys ─────────────────────────────────────────────────


async def new_key(db, monkeypatch, team=None):
    api = AsyncMock()
    monkeypatch.setattr(portal_keys, "next_key_id", AsyncMock(return_value=1))
    made, _ = await issue_portal_key(api, db, user_id="HONG", team_id=team, metadata={})
    sent = api.generate_key.await_args.kwargs
    return hashlib.sha256(made.encode()).hexdigest(), (sent["tpm_limit"], sent["rpm_limit"])


async def test_a_new_personal_key_gets_none_and_is_written_down(db, monkeypatch):
    assert (await new_key(db, monkeypatch))[1] == SET
    assert await written_down(db) == {}
    await only_in_gateway(db, db, by="ADMIN")
    made, sent = await new_key(db, monkeypatch)
    assert sent == NONE
    assert (await written_down(db))[made] == SET
    assert (await new_key(db, monkeypatch, "team-x"))[1] == SET, "keys of teams stay as they are"
    assert len(await written_down(db)) == 3
    await add_key(db, made, tpm=None, rpm=None)
    await count_in_both(db, db, by="ADMIN")
    assert (await in_litellm(db))[made] == SET
    assert (await new_key(db, monkeypatch))[1] == SET


async def test_a_key_is_written_down_before_litellm_has_it(db, monkeypatch):
    """LiteLLM may have made one although its answer was an error or never came."""
    await only_in_gateway(db, db, by="ADMIN")
    before, made = set(await written_down(db)), []

    async def generate(key, **_):
        made.append(hashlib.sha256(key.encode()).hexdigest())
        if len(made) == 1:
            raise ConnectionError("no answer")
        return {}

    monkeypatch.setattr(portal_keys, "next_key_id", AsyncMock(side_effect=[1, 2]))
    monkeypatch.setattr(portal_keys.asyncio, "sleep", AsyncMock())
    await issue_portal_key(AsyncMock(generate_key=generate), db, user_id="HONG", team_id=None, metadata={})
    assert len(made) == 2 and set(await written_down(db)) - before == set(made)


# ─── Filling again ────────────────────────────────────────────


async def test_what_was_emptied_is_filled_and_nothing_else(db):
    before = await in_litellm(db)
    await only_in_gateway(db, db, by="ADMIN")
    await db.execute(text('UPDATE "LiteLLM_VerificationToken" SET tpm_limit = 3 WHERE token = :key'), {"key": key(2)})
    await count_in_both(db, db, by="ADMIN")
    assert await in_litellm(db) == before | {key(2): (3, None)}
    assert await written_down(db) == {}
    assert await counts(db) == (False, 1, 4, 0)


async def test_a_key_that_got_a_total_of_its_own_meanwhile_keeps_it(db):
    await only_in_gateway(db, db, by="ADMIN")
    await limit(db, Subject("key", key_hash=key(1)), "*")  # unlimited, so LiteLLM has nothing
    await count_in_both(db, db, by="ADMIN")
    assert (await in_litellm(db))[key(1)] == NONE
    assert await written_down(db) == {}


async def test_twice_is_the_same_as_once(db):
    before = await in_litellm(db)
    for _ in range(2):
        await only_in_gateway(db, db, by="ADMIN")
    assert await written_down(db) == {key(1): SET, key(2): SET}
    for _ in range(2):
        await count_in_both(db, db, by="ADMIN")
    assert await in_litellm(db) == before


async def test_filling_that_stopped_half_way_goes_on(db, monkeypatch):
    before = await in_litellm(db)
    await only_in_gateway(db, db, by="ADMIN")
    monkeypatch.setattr(personal_key_rates, "_PART", 1)
    fill, calls = personal_key_rates._fill, []

    async def stops(*args):
        calls.append(args)
        if len(calls) == 2:
            raise RuntimeError("stopped")
        await fill(*args)

    monkeypatch.setattr(personal_key_rates, "_fill", stops)
    with pytest.raises(RuntimeError):
        await count_in_both(db, db, by="ADMIN")
    await db.rollback()
    assert await counts(db) == (False, 1, 3, 1), "the screen shows that one is left"
    monkeypatch.setattr(personal_key_rates, "_fill", fill)
    await count_in_both(db, db, by="ADMIN")
    assert await in_litellm(db) == before


# ─── What the screens get ─────────────────────────────────────


async def test_the_screen_for_it(client, db):
    await db.execute(text("INSERT INTO custom_users(user_id, display_name) VALUES ('KIM', 'Kim')"))
    sign_in(person("HONG"), db)
    for method in ("GET", "PUT", "DELETE"):
        assert (await client.request(method, PATH)).status_code == 403
    sign_in(person("ADMIN", GlobalRole.SUPER_USER), db)
    first = (await client.get(PATH)).json()
    other = [
        {"user_id": "KIM", "name": "Kim", "key_alias": alias, "tpm": tpm, "rpm": rpm}
        for alias, tpm, rpm in (("003", 5000, 1000), ("005", 100_000, None), ("333", 100_000, 1000))
    ]
    assert first == {
        "only_gateway": False,
        "tpm": 100_000,
        "rpm": 1000,
        "same": 2,
        "other": 3,
        "emptied": 0,
        "items": other,
        "default": {"tpm": 100_000, "rpm": 1000},
    }
    assert (await client.get(PATH, params={"page": 2, "page_size": 2})).json()["items"] == other[2:]
    done = (await client.put(PATH)).json()
    assert done == first | {"only_gateway": True, "same": 0, "emptied": 2}
    assert (await client.get("/api/settings")).json()["personal_rates_only_gateway"] is True
    assert (await client.delete(PATH)).json() == first
    assert (await client.get("/api/settings")).json()["personal_rates_only_gateway"] is False


async def test_a_table_says_what_litellm_holds_every_personal_key_to(db, litellm):  # noqa: F811
    held = {"tpm": 100_000, "rpm": 1000}

    async def per_key(subject):
        return (await table(db, litellm, subject))["per_key"]

    assert [await per_key(s) for s in (PERSON, EVERYONE, Subject("group", "vip"))] == [held] * 3
    assert [await per_key(s) for s in (TEAM, OF_KEYS, Subject("key", key_hash=KEY1))] == [None] * 3
    await only_in_gateway(db, db, by="ADMIN")
    assert await per_key(PERSON) is None

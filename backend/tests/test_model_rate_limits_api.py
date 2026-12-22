"""Reading and changing per-model rate limits, and what the gateway is told."""

import os
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.auth.deps import get_current_user
from app.clients.litellm import get_litellm_client
from app.config import settings
from app.db.models.custom_model_rate_limit import CustomModelRateLimit
from app.db.models.custom_user import CustomUser, GlobalRole
from app.db.session import get_db, get_litellm_db
from app.main import app
from app.services import model_rate_limits as rate_limit_service

ADMIN = "/api/admin/model-rate-limits"
KEY1, KEY2, KEY3 = "1" * 64, "2" * 64, "3" * 64


def person(user_id, role=GlobalRole.USER):
    return CustomUser(user_id=user_id, email=f"{user_id}@example.com", global_role=role)


@pytest.fixture
def client():
    yield AsyncClient(transport=ASGITransport(app=app), base_url="http://portal")
    app.dependency_overrides.clear()


def sign_in(user, db=None):
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: db or AsyncMock()
    app.dependency_overrides[get_litellm_db] = lambda: db or AsyncMock()


@pytest.fixture
async def db():
    url = os.environ.get("RATE_LIMIT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set RATE_LIMIT_TEST_DATABASE_URL to a throwaway PostgreSQL to exercise the queries")
    engine = create_async_engine(url)
    async with engine.connect() as conn:
        # Every commit in the code under test lands in this outer transaction, which is rolled back.
        outer = await conn.begin()
        await conn.run_sync(CustomModelRateLimit.__table__.create, checkfirst=True)
        for statement in (
            'CREATE TEMP TABLE "LiteLLM_VerificationToken"'
            "(token text, key_alias text, user_id text, team_id text, metadata jsonb)",
            'CREATE TEMP TABLE "LiteLLM_TeamTable"(team_id text, team_alias text, metadata jsonb)',
            'CREATE TEMP TABLE "LiteLLM_TeamMembership"(user_id text, team_id text)',
            """INSERT INTO "LiteLLM_TeamTable" VALUES ('team-x','X','{"model_rpm_limit": {"org/A": 700}}'),
               ('team-y','Y','{}'), ('team-z','Z',NULL)""",
            """INSERT INTO "LiteLLM_TeamMembership" VALUES ('HONG','team-x'),('HONG','team-y'),('KIM','team-x')""",
            f"""INSERT INTO "LiteLLM_VerificationToken" VALUES
               ('{KEY1}','hong-1','HONG','team-x','{{"model_tpm_limit": {{"org/A": 5000}}}}'),
               ('{KEY2}','hong-2','HONG',NULL,'{{}}'),
               ('{KEY3}','kim-1','KIM','team-x','{{"model_rpm_limit": null}}')""",
        ):
            await conn.execute(text(statement))
        async with AsyncSession(bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint") as session:
            yield session
        await outer.rollback()
    await engine.dispose()


def body(**changes):
    return {"model": "org/A", "scope": "user", "rpm": 100, "tpm": None} | changes


async def put(client, **changes):
    response = await client.put(ADMIN, json=body(**changes))
    assert response.status_code == 200, response.text
    return response.json()


# ─── Who may do what ──────────────────────────────────────────


async def test_only_super_users_read_or_change_rules(client):
    sign_in(person("HONG"))
    assert (await client.get(ADMIN, params={"model": "org/A"})).status_code == 403
    assert (await client.get(f"{ADMIN}/applied", params={"user_id": "KIM"})).status_code == 403
    assert (await client.put(ADMIN, json=body())).status_code == 403
    assert (await client.delete(f"{ADMIN}/7e0f1a34-0000-4000-8000-000000000000")).status_code == 403


@pytest.mark.parametrize(
    "changes",
    [
        {"model": "*"},
        {"model": "  "},
        {"model": "a,b"},
        {"rpm": 0},
        {"tpm": -1},
        {"scope": "organization"},
        {"scope": "team", "user_id": "HONG"},
        {"scope": "key", "key_hash": "sk-a-raw-key"},
    ],
)
async def test_bad_rules_are_refused(client, changes):
    sign_in(person("admin", GlobalRole.SUPER_USER))
    assert (await client.put(ADMIN, json=body(**changes))).status_code == 422


@pytest.mark.parametrize(
    ("method", "path", "asked"), [("GET", "rate-limits", None), ("POST", "key-owners", {"key_hashes": [KEY1]})]
)
async def test_the_gateway_needs_the_shared_key(client, monkeypatch, method, path, asked):
    monkeypatch.setattr(settings, "external_api_key", "shared")
    sign_in(person("HONG"))
    assert (await client.request(method, f"/api/external/{path}", json=asked)).status_code == 422
    wrong = await client.request(method, f"/api/external/{path}", json=asked, headers={"X-Api-Key": "nope"})
    assert wrong.status_code == 401


# ─── Rules ────────────────────────────────────────────────────


async def test_saving_twice_changes_the_same_rule(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    first = await put(client, rpm=100)
    second = await put(client, rpm=250, tpm=9000)
    assert first["id"] == second["id"]
    rules = (await client.get(ADMIN, params={"model": "org/A"})).json()["rules"]
    assert [(r["rpm"], r["tpm"], r["updated_by"]) for r in rules] == [(250, 9000, "admin")]


async def test_an_empty_default_is_no_rule_and_an_empty_exception_is_unlimited(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    await put(client, rpm=100)
    assert await put(client, rpm=None) is None
    kept = await put(client, rpm=None, user_id="HONG")
    assert (kept["user_id"], kept["rpm"], kept["tpm"]) == ("HONG", None, None)
    rules = (await client.get(ADMIN, params={"model": "org/A"})).json()["rules"]
    assert [r["user_id"] for r in rules] == ["HONG"]


async def test_deleting_an_exception(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    made = await put(client, user_id="HONG")
    assert (await client.delete(f"{ADMIN}/{made['id']}")).json() == {"deleted": True, "id": made["id"]}
    assert (await client.delete(f"{ADMIN}/{made['id']}")).status_code == 404


async def test_the_model_view_names_subjects_and_shows_what_is_still_in_litellm(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    await put(client, scope="team", team_id="team-x", rpm=2000)
    await put(client, scope="key", key_hash=KEY2, rpm=50)
    await put(client, model="other", rpm=1)
    seen = (await client.get(ADMIN, params={"model": "org/A"})).json()
    names = {r["scope"]: (r["team_alias"], r["key_alias"], r["key_owner"]) for r in seen["rules"]}
    assert names == {"team": ("X", None, None), "key": (None, "hong-2", "HONG")}
    assert sorted((r["scope"], r["name"], r["rpm"], r["tpm"]) for r in seen["litellm"]) == [
        ("key", "hong-1", None, 5000),
        ("team", "X", 700, None),
    ]


# ─── What applies to someone ──────────────────────────────────


async def seed_example(client):
    await put(client, scope="user", rpm=100)
    await put(client, scope="team_user", rpm=60)
    await put(client, scope="team_user", team_id="team-x", rpm=90)
    await put(client, scope="key", rpm=30)
    await put(client, scope="key", key_hash=KEY2, rpm=50)
    await put(client, scope="team", rpm=500)


def rows(response, *fields):
    assert response.status_code == 200, response.text
    return sorted(tuple(r[f] or "" for f in fields) for r in response.json()["limits"])


async def test_limits_applied_to_a_user(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    await seed_example(client)
    applied = await client.get(f"{ADMIN}/applied", params={"user_id": "HONG"})
    assert rows(applied, "scope", "team_alias", "key_alias", "rpm", "source") == [
        ("key", "", "", 30, "default"),
        ("key", "", "hong-2", 50, "exception"),
        ("team", "X", "", 500, "default"),
        ("team", "Y", "", 500, "default"),
        ("team_user", "X", "", 90, "team"),
        ("team_user", "Y", "", 60, "default"),
        ("user", "", "", 100, "default"),
    ]


async def test_limits_applied_to_a_team_include_its_people(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    await seed_example(client)
    await put(client, scope="team_user", team_id="team-x", user_id="KIM", rpm=120)
    applied = await client.get(f"{ADMIN}/applied", params={"team_id": "team-x"})
    assert rows(applied, "scope", "user_id", "rpm", "source") == [
        ("team", "", 500, "default"),
        ("team_user", "", 90, "team"),
        ("team_user", "KIM", 120, "exception"),
    ]


async def test_applied_needs_exactly_one_subject(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    assert (await client.get(f"{ADMIN}/applied")).status_code == 422
    both = {"user_id": "HONG", "team_id": "team-x"}
    assert (await client.get(f"{ADMIN}/applied", params=both)).status_code == 422


async def test_a_user_sees_their_own_limits_only(client, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    await seed_example(client)
    await put(client, scope="user", user_id="KIM", rpm=7)
    sign_in(person("HONG"), db)
    mine = await client.get("/api/me/model-rate-limits")
    assert ("user", 100, "default") in rows(mine, "scope", "rpm", "source")
    assert KEY3 not in mine.text and "KIM" not in mine.text


# ─── What the gateway is told ─────────────────────────────────


@pytest.fixture
def gateway(client, monkeypatch):
    monkeypatch.setattr(settings, "external_api_key", "shared")
    monkeypatch.setattr(rate_limit_service, "_names", rate_limit_service.Names())
    monkeypatch.setattr(rate_limit_service, "_read_again_at", float("-inf"))
    client.headers["X-Api-Key"] = "shared"
    return client


async def test_the_gateway_gets_every_rule_and_the_names_of_the_models(gateway, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    known = [
        {"model_name": "org/A", "model_info": {"id": "deployment-of-a"}, "litellm_params": {"model": "hosted_vllm/A"}}
    ]
    app.dependency_overrides[get_litellm_client] = lambda: AsyncMock(get_model_info=AsyncMock(return_value=known))
    await put(gateway, scope="user", rpm=100, tpm=5000)
    await put(gateway, scope="team_user", team_id="team-x", user_id="HONG", rpm=None)
    answer = (await gateway.get("/api/external/rate-limits")).json()
    everyone = {"team_id": "", "user_id": "", "key_hash": ""}
    assert sorted(answer["rules"], key=lambda r: r["scope"], reverse=True) == [
        {"model": "org/A", "scope": "user", "rpm": 100, "tpm": 5000} | everyone,
        {"model": "org/A", "scope": "team_user", "rpm": None, "tpm": None}
        | everyone
        | {"team_id": "team-x", "user_id": "HONG"},
    ]
    assert answer["names"] == {
        "models": ["org/A"],
        "by_deployment_id": {"deployment-of-a": "org/A"},
        "by_target": {"hosted_vllm/A": ["org/A"]},
    }


async def test_the_rules_still_come_when_litellm_cannot_list_its_models(gateway, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    down = AsyncMock(get_model_info=AsyncMock(side_effect=RuntimeError("down")))
    app.dependency_overrides[get_litellm_client] = lambda: down
    await put(gateway, scope="user", rpm=100)
    answer = (await gateway.get("/api/external/rate-limits")).json()
    assert [r["rpm"] for r in answer["rules"]] == [100]
    assert answer["names"] == {"models": [], "by_deployment_id": {}, "by_target": {}}


async def test_the_gateway_gets_the_owners_of_many_keys_at_once(gateway, db):
    sign_in(person("nobody"), db)
    asked = {"key_hashes": [KEY1, KEY2, KEY3, "9" * 64]}
    answer = await gateway.post("/api/external/key-owners", json=asked)
    assert answer.json()["owners"] == {KEY1: ["HONG", "team-x"], KEY2: ["HONG", ""], KEY3: ["KIM", "team-x"]}


@pytest.mark.parametrize("key_hashes", [["sk-a-raw-key"], [KEY1] * 1001])
async def test_owners_are_asked_by_hash_and_a_thousand_at_most(gateway, key_hashes):
    sign_in(person("nobody"))
    answer = await gateway.post("/api/external/key-owners", json={"key_hashes": key_hashes})
    assert answer.status_code == 422

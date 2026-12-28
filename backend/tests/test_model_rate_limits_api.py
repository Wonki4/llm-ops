"""The per-model rate limits of the signed-in user, and what the gateway is told."""

import time
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import text

from app.clients.litellm import get_litellm_client
from app.config import settings
from app.db.models.custom_model_budget import CustomModelBudget
from app.db.models.custom_model_rate_limit import CustomModelRateLimit
from app.db.models.custom_user import GlobalRole
from app.jobs.apply_cost_schedule import schedule_tz
from app.main import app
from app.services.access_group_settings import save_default, save_names
from app.services.budget_periods import today
from tests.conftest import KEY1, KEY2, KEY3, person, sign_in

ME = "/api/me/model-rate-limits"


async def put(db, model="org/A", scope="user", **values):
    db.add(CustomModelRateLimit(model=model, scope=scope, **values))
    await db.commit()


# ─── Who may do what ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("method", "path", "asked"),
    [
        ("GET", "rate-limits", None),
        ("POST", "key-owners", {"key_hashes": [KEY1]}),
        ("POST", "spend", {"id": "one", "rows": []}),
        ("POST", "spend-totals", {"totals": []}),
    ],
)
async def test_the_gateway_needs_the_shared_key(client, monkeypatch, method, path, asked):
    monkeypatch.setattr(settings, "external_api_key", "shared")
    sign_in(person("HONG"))
    assert (await client.request(method, f"/api/external/{path}", json=asked)).status_code == 422
    wrong = await client.request(method, f"/api/external/{path}", json=asked, headers={"X-Api-Key": "nope"})
    assert wrong.status_code == 401


# ─── What applies to someone ──────────────────────────────────


async def seed_example(db):
    await put(db, scope="user", rpm=100)
    await put(db, scope="team_user", rpm=60)
    await put(db, scope="team_user", team_id="team-x", rpm=90)
    await put(db, scope="key", rpm=30)
    await put(db, scope="key", key_hash=KEY2, rpm=50)
    await put(db, scope="team", rpm=500)


def rows(response, *fields):
    assert response.status_code == 200, response.text
    return sorted(tuple(r[f] or "" for f in fields) for r in response.json()["limits"])


async def test_limits_applied_to_a_user(client, db):
    await seed_example(db)
    sign_in(person("HONG"), db)
    applied = await client.get(ME)
    assert rows(applied, "scope", "team_alias", "key_alias", "rpm", "source") == [
        ("key", "", "", 30, "default"),
        ("key", "", "hong-2", 50, "exception"),
        ("team", "X", "", 500, "default"),
        ("team", "Y", "", 500, "default"),
        ("team_user", "X", "", 90, "team"),
        ("team_user", "Y", "", 60, "default"),
        ("user", "", "", 100, "default"),
    ]


async def test_a_user_sees_their_own_limits_only(client, db):
    await seed_example(db)
    await put(db, scope="user", user_id="KIM", rpm=7)
    sign_in(person("HONG"), db)
    mine = await client.get(ME)
    assert ("user", 100, "default") in rows(mine, "scope", "rpm", "source")
    assert KEY3 not in mine.text and "KIM" not in mine.text


async def test_a_user_in_a_group_has_the_limit_of_the_group(client, db):
    """It counts for the person, and their screen says nothing of a group."""
    await seed_example(db)
    await put(db, scope="group", team_id="developers", rpm=250)
    await put(db, scope="group", team_id="team-x", rpm=1)
    await db.execute(text("""INSERT INTO "LiteLLM_UserTable"(user_id, models) VALUES ('HONG', '{developers}')"""))
    sign_in(person("HONG"), db)
    mine = await client.get(ME)
    assert ("user", "", "HONG", 250, "group") in rows(mine, "scope", "team_id", "user_id", "rpm", "source")
    assert [r for r in mine.json()["limits"] if r["scope"] == "group" or r["rpm"] == 1] == []


# ─── What the gateway is told ─────────────────────────────────


async def test_the_gateway_gets_every_rule_and_the_names_of_the_models(gateway, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    of_a = {"model_info": {"id": "deployment-of-a"}, "litellm_params": {"model": "hosted_vllm/A"}}
    known = [{"model_name": "org/A"} | of_a, {"model_name": "old"} | of_a]  # LiteLLM lists its aliases at the end
    app.dependency_overrides[get_litellm_client] = lambda: AsyncMock(get_model_info=AsyncMock(return_value=known))
    await put(db, scope="user", rpm=100, tpm=5000)
    await put(db, scope="team_user", team_id="team-x", user_id="HONG", rpm=None)
    answer = (await gateway.get("/api/external/rate-limits")).json()
    everyone = {"team_id": "", "user_id": "", "key_hash": ""}
    assert sorted(answer["rules"], key=lambda r: r["scope"], reverse=True) == [
        {"model": "org/A", "scope": "user", "rpm": 100, "tpm": 5000} | everyone,
        {"model": "org/A", "scope": "team_user", "rpm": None, "tpm": None}
        | everyone
        | {"team_id": "team-x", "user_id": "HONG"},
    ]
    assert answer["names"] == {
        "models": ["old", "org/A"],
        "by_deployment_id": {"deployment-of-a": "org/A"},
        "aliases": {"deployment-of-a": ["old"]},
        "by_target": {"hosted_vllm/A": ["old", "org/A"]},
    }


async def test_the_gateway_gets_budgets_prices_and_periods(gateway, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    deployments = [
        {"model_name": "A", "model_info": {"id": "a1", "output_cost_per_token": 5e-6}, "litellm_params": {}},
        {"model_name": "A", "model_info": {"id": "a2"}, "litellm_params": {"input_cost_per_token": 1e-6}},
        {"model_name": "A", "model_info": None},
    ]
    app.dependency_overrides[get_litellm_client] = lambda: AsyncMock(get_model_info=AsyncMock(return_value=deployments))
    db.add(CustomModelBudget(model="*", scope="user", nanos=50 * 10**9))
    db.add(CustomModelBudget(model="A", scope="user", user_id="HONG", nanos=None))
    hours, ten = {"period": "1h"}, {"period": "10d", "since": today() - timedelta(days=13)}
    db.add(CustomModelBudget(model="B", scope="user", nanos=1, **hours))
    db.add(CustomModelBudget(model="C", scope="user", nanos=2, **ten))
    await db.commit()
    answer = (await gateway.get("/api/external/rate-limits")).json()
    subject = {"scope": "user", "team_id": "", "key_hash": "", "outside_total": False}
    assert sorted(answer["budgets"], key=lambda b: b["model"]) == [
        subject | {"model": "*", "user_id": "", "nanos": 50 * 10**9, "cycle": "1mo"},
        subject | {"model": "A", "user_id": "HONG", "nanos": None, "cycle": "1mo"},
        subject | {"model": "B", "user_id": "", "nanos": 1, "cycle": "1h"},
        subject | {"model": "C", "user_id": "", "nanos": 2, "cycle": f"10d@{ten['since']}"},
    ]
    assert answer["prices"] == {"a1": [0.0, 5e-6, 0.0, 0.0], "a2": [1e-6, 0.0, 0.0, 0.0]}
    windows = answer["windows"]
    assert windows.keys() == {"1mo", "1h", f"10d@{ten['since']}"}
    now, day = time.time(), 86400
    [(name, starts_at, ends_at, starts_again), *more] = windows["1mo"]
    assert name.startswith("1mo@") and starts_at <= now < ends_at < now + 32 * day and len(more) == 2
    assert more[0][1] == ends_at
    assert starts_again == datetime.fromtimestamp(ends_at, schedule_tz()).date().isoformat()
    assert windows["1h"][0][3] == datetime.fromtimestamp(windows["1h"][0][2], schedule_tz()).isoformat()
    assert windows["1h"][-1][2] > now + 2 * day, "a backend that is away does not lift a budget soon"
    assert windows[f"10d@{ten['since']}"][0][3] == (today() + timedelta(days=7)).isoformat()


async def test_a_price_that_changed_with_the_hour_needs_no_new_answer_of_litellm(gateway, db, monkeypatch):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    night = {"hours_utc": "01:00-09:00", "input_cost_per_token": 1e-6}
    deployment = {"model_name": "A", "model_info": {"id": "a", "off_peak_pricing": night, "input_cost_per_token": 2e-6}}
    litellm = AsyncMock(get_model_info=AsyncMock(return_value=[deployment]))
    app.dependency_overrides[get_litellm_client] = lambda: litellm
    clock = MagicMock(wraps=datetime)
    monkeypatch.setattr("app.api.model_rate_limits.datetime", clock)
    prices = []
    for hour in ("00:59:59", "01:00:01"):
        clock.now.return_value = datetime.fromisoformat(f"2026-12-22T{hour}+00:00")
        prices.append((await gateway.get("/api/external/rate-limits")).json()["prices"]["a"][0])
    assert prices == [2e-6, 1e-6]
    litellm.get_model_info.assert_awaited_once()


async def test_the_rules_still_come_when_litellm_cannot_list_its_models(gateway, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    down = AsyncMock(get_model_info=AsyncMock(side_effect=RuntimeError("down")))
    app.dependency_overrides[get_litellm_client] = lambda: down
    await put(db, scope="user", rpm=100)
    answer = (await gateway.get("/api/external/rate-limits")).json()
    assert [r["rpm"] for r in answer["rules"]] == [100]
    assert (answer["names"], answer["prices"]) == (None, None)
    assert (answer["budgets"], answer["windows"]) == ([], {})


async def test_the_gateway_gets_the_owners_of_many_keys_at_once(gateway, db):
    sign_in(person("nobody"), db)
    asked = {"key_hashes": [KEY1, KEY2, KEY3, "9" * 64]}

    async def owners():
        return (await gateway.post("/api/external/key-owners", json=asked)).json()["owners"]

    of_teams = {KEY1: ["HONG", "team-x", []], KEY3: ["KIM", "team-x", []]}
    assert await owners() == of_teams | {KEY2: ["HONG", "", []]}
    # What a person was given comes with their personal keys, without the words that only mean all or nothing.
    await db.execute(
        text("""INSERT INTO "LiteLLM_UserTable"(user_id, models) VALUES
                ('HONG', '{all-proxy-models,vip,glm-5}'), ('KIM', '{vip}')""")
    )
    assert await owners() == of_teams | {KEY2: ["HONG", "", ["vip", "glm-5"]]}
    await db.execute(text("""UPDATE "LiteLLM_UserTable" SET models = '{no-default-models}'"""))
    assert await owners() == of_teams | {KEY2: ["HONG", "", []]}


async def test_the_gateway_gets_the_groups_with_the_largest_budget_first(gateway, db):
    sign_in(person("nobody"), db)
    app.dependency_overrides[get_litellm_client] = lambda: AsyncMock(get_model_info=AsyncMock(return_value=[]))
    answer = (await gateway.get("/api/external/rate-limits")).json()
    assert (answer["groups"], answer["budget_groups"]) == ([], {})
    await put(db, scope="group", team_id="only-rpm", rpm=1)
    for model, group, nanos, period in (
        ("A", "a", 100, "1mo"),
        ("A", "b", 5, "1d"),
        ("A", "everyone", 3, "1d"),
        ("B", "a", None, "1mo"),
        ("B", "b", 9, "1mo"),
    ):
        db.add(CustomModelBudget(model=model, scope="group", team_id=group, nanos=nanos, period=period))
    db.add(CustomModelBudget(model="A", scope="team", team_id="team-x", nanos=1000))
    await db.commit()
    answer = (await gateway.get("/api/external/rate-limits")).json()
    assert answer["budget_groups"] == {"A": ["b", "a", "everyone"], "B": ["a", "b"]}


async def test_a_gateway_from_before_gets_the_order_the_groups_had(gateway, db):
    """Nobody has another budget because the backend is new and the gateway is not yet."""
    sign_in(person("nobody"), db)
    app.dependency_overrides[get_litellm_client] = lambda: AsyncMock(get_model_info=AsyncMock(return_value=[]))
    for group in ("a", "b", "everyone", "vip"):
        await put(db, scope="group", team_id=group, rpm=1)
    await save_names(db, ["vip", "without-values", "everyone", "b"], "ADMIN")
    await save_default(db, "everyone", "ADMIN")
    answer = (await gateway.get("/api/external/rate-limits")).json()
    assert answer["groups"] == ["vip", "b", "a", "everyone"]


@pytest.mark.parametrize("key_hashes", [["sk-a-raw-key"], [KEY1] * 1001])
async def test_owners_are_asked_by_hash_and_a_thousand_at_most(gateway, key_hashes):
    sign_in(person("nobody"))
    answer = await gateway.post("/api/external/key-owners", json={"key_hashes": key_hashes})
    assert answer.status_code == 422

"""The per-model rate limits of the signed-in user, and what the gateway is told."""

import time
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.clients.litellm import get_litellm_client
from app.config import settings
from app.db.models.custom_model_budget import CustomModelBudget
from app.db.models.custom_model_rate_limit import CustomModelRateLimit
from app.db.models.custom_user import GlobalRole
from app.main import app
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
        ("POST", "spend-totals", {"month": "2026-12", "totals": []}),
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


# ─── What the gateway is told ─────────────────────────────────


async def test_the_gateway_gets_every_rule_and_the_names_of_the_models(gateway, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    known = [
        {"model_name": "org/A", "model_info": {"id": "deployment-of-a"}, "litellm_params": {"model": "hosted_vllm/A"}}
    ]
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
        "models": ["org/A"],
        "by_deployment_id": {"deployment-of-a": "org/A"},
        "by_target": {"hosted_vllm/A": ["org/A"]},
    }


async def test_the_gateway_gets_budgets_prices_and_months(gateway, db):
    sign_in(person("admin", GlobalRole.SUPER_USER), db)
    deployments = [
        {"model_name": "A", "model_info": {"id": "a1", "output_cost_per_token": 5e-6}, "litellm_params": {}},
        {"model_name": "A", "model_info": {"id": "a2"}, "litellm_params": {"input_cost_per_token": 1e-6}},
        {"model_name": "A", "model_info": None},
    ]
    app.dependency_overrides[get_litellm_client] = lambda: AsyncMock(get_model_info=AsyncMock(return_value=deployments))
    db.add(CustomModelBudget(model="*", scope="user", nanos=50 * 10**9))
    db.add(CustomModelBudget(model="A", scope="user", user_id="HONG", nanos=None))
    await db.commit()
    answer = (await gateway.get("/api/external/rate-limits")).json()
    subject = {"scope": "user", "team_id": "", "key_hash": ""}
    assert sorted(answer["budgets"], key=lambda b: b["model"]) == [
        subject | {"model": "*", "user_id": "", "nanos": 50 * 10**9},
        subject | {"model": "A", "user_id": "HONG", "nanos": None},
    ]
    assert answer["prices"] == {"a1": [0.0, 5e-6, 0.0, 0.0], "a2": [1e-6, 0.0, 0.0, 0.0]}
    assert [len(month) for month in answer["months"]] == [2, 2, 2]
    now = time.time()
    assert now < answer["months"][0][1] < now + 32 * 86400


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
    assert (answer["budgets"], len(answer["months"])) == ([], 3)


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

"""The caller's own personal-key usage (``/api/me/personal-usage``) and the reset time of the
personal budget on ``/api/me`` (mock DBs)."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.db.session import get_litellm_db
from app.main import app


def _result(*, scalar=None, first=None, mappings=None):
    r = MagicMock()
    r.scalar.return_value = scalar
    r.scalar_one_or_none.return_value = scalar
    r.mappings.return_value.first.return_value = first
    r.mappings.return_value.__iter__.return_value = iter(mappings or [])
    return r


def _key(token, *, team_id=None, alias=None):
    return {
        "token": token,
        "user_id": "user001",
        "team_id": team_id,
        "key_alias": None,
        "key_name": None,
        "metadata": {"display_alias": alias or token},
    }


def _usage(api_key, model, spend, *, requests=1, prompt=100, completion=10, cache=0):
    return {
        "api_key": api_key,
        "user_id": "user001",
        "model": model,
        "total_tokens": prompt + completion,
        "input_tokens": prompt,
        "output_tokens": completion,
        "cache_read_tokens": cache,
        "api_requests": requests,
        "spend": spend,
    }


@pytest.fixture
def litellm_db():
    holder = {"db": AsyncMock()}
    app.dependency_overrides[get_litellm_db] = lambda: holder["db"]
    yield holder
    app.dependency_overrides.pop(get_litellm_db, None)


def _litellm_db(*, live=(), deleted=(), usage=()):
    """A LiteLLM DB that answers the key lookups and, like the real table, returns usage only
    for the keys the query names."""
    db = AsyncMock()
    db.calls = []

    async def execute(stmt, params=None):
        sql = str(stmt)
        db.calls.append((sql, params))
        if "LiteLLM_DeletedVerificationToken" in sql:
            return _result(mappings=list(deleted))
        if "LiteLLM_VerificationToken" in sql:
            return _result(mappings=list(live))
        if "LiteLLM_DailyUserSpend" in sql:
            return _result(mappings=[r for r in usage if r["api_key"] in params["tokens"]])
        return _result()

    db.execute = AsyncMock(side_effect=execute)
    return db


async def test_personal_usage_covers_only_the_callers_team_less_keys(client_for_user, regular_user, litellm_db):
    db = _litellm_db(
        live=[_key("p-live", alias="my-cli"), _key("t-live", team_id="team-1", alias="team-bot")],
        deleted=[_key("p-old", alias="old-notebook")],
        usage=[
            _usage("p-live", "glm", 1.25, requests=4, prompt=1000, completion=200, cache=300),
            _usage("p-live", "gpt-4o", 2.0, requests=1, prompt=500, completion=50),
            _usage("p-old", "glm", 0.5, requests=2),
            _usage("t-live", "glm", 60.0, requests=99),
        ],
    )
    litellm_db["db"] = db
    async with client_for_user(regular_user) as client:
        resp = await client.get("/api/me/personal-usage?start_date=2026-12-01&end_date=2026-12-17")
    assert resp.status_code == 200, resp.text
    body = resp.json()

    # Team-key usage never shows up here, deleted personal keys still do.
    assert [(k["alias"], k["state"], k["personal"]) for k in body["keys"]] == [
        ("my-cli", "active", True),
        ("old-notebook", "deleted", True),
    ]
    first = body["keys"][0]
    assert first["spend"] == pytest.approx(3.25) and first["api_requests"] == 5
    assert [(m["model"], m["spend"]) for m in first["models"]] == [("gpt-4o", 2.0), ("glm", 1.25)]
    assert body["totals"]["spend"] == pytest.approx(3.75)
    assert (body["totals"]["api_requests"], body["totals"]["cache_read_tokens"]) == (7, 300)

    # Scoped to the caller and to the requested dates.
    key_lookups = [params for sql, params in db.calls if "VerificationToken" in sql]
    assert key_lookups and all(p["user_id"] == "user001" for p in key_lookups)
    usage_params = next(params for sql, params in db.calls if "LiteLLM_DailyUserSpend" in sql)
    assert sorted(usage_params["tokens"]) == ["p-live", "p-old"]
    assert (usage_params["start"], usage_params["end"]) == ("2026-12-01", "2026-12-17")


async def test_personal_usage_is_empty_without_personal_keys(client_for_user, regular_user, litellm_db):
    db = _litellm_db(live=[_key("t-live", team_id="team-1")], usage=[_usage("t-live", "glm", 60.0)])
    litellm_db["db"] = db
    async with client_for_user(regular_user) as client:
        resp = await client.get("/api/me/personal-usage?start_date=2026-12-01&end_date=2026-12-17")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["keys"] == []
    assert body["totals"] == {
        "total_tokens": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "api_requests": 0,
        "spend": 0.0,
    }
    assert not any("LiteLLM_DailyUserSpend" in sql for sql, _ in db.calls)


async def test_personal_usage_needs_both_dates(client_for_user, regular_user, litellm_db):
    litellm_db["db"] = _litellm_db()
    async with client_for_user(regular_user) as client:
        resp = await client.get("/api/me/personal-usage?start_date=2026-12-01")
    assert resp.status_code == 422


@pytest.mark.parametrize(
    ("reset_at", "expected"),
    [(datetime(2027, 1, 1, tzinfo=UTC), "2027-01-01T00:00:00+00:00"), (None, None)],
)
async def test_me_reports_when_the_personal_budget_resets(
    client_for_user, regular_user, mock_db, litellm_db, reset_at, expected
):
    mock_db.execute = AsyncMock(return_value=_result(scalar="true"))
    db = AsyncMock()
    user_row = {
        "spend": 42.1,
        "max_budget": 50,
        "models": ["beta-models"],
        "tpm_limit": None,
        "rpm_limit": None,
        "budget_duration": "30d" if reset_at else None,
        "budget_reset_at": reset_at,
    }

    async def execute(stmt, params=None):
        if "LiteLLM_UserTable" in str(stmt):
            assert "budget_reset_at" in str(stmt)
            return _result(first=user_row)
        return _result(scalar=None)

    db.execute = AsyncMock(side_effect=execute)
    litellm_db["db"] = db
    async with client_for_user(regular_user) as client:
        resp = await client.get("/api/me")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["budget_reset_at"] == expected
    assert (body["spend"], body["max_budget"]) == (42.1, 50)

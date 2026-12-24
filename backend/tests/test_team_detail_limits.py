"""The team page shows the TPM and RPM LiteLLM applies to the whole team."""

from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient

from app.db.session import get_db, get_litellm_db
from app.main import app

TEAM_ROW = {
    "team_id": "team-1",
    "team_alias": "Alpha Team",
    "max_budget": None,
    "spend": 0.0,
    "budget_duration": None,
    "budget_reset_at": None,
    "models": [],
    "members": [],
    "admins": [],
    "tpm_limit": 900_000,
    "rpm_limit": 600,
    "metadata": {"model_rpm_limit": {"gpt-4o": 50}},
}


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def __iter__(self):
        return iter(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None

    def scalar(self):
        return None


class _FakeSession:
    async def execute(self, stmt, params=None):
        sql = str(stmt)
        if "t.access_group_ids" not in sql and 'FROM "LiteLLM_TeamTable" WHERE' in sql:
            # Only the selected columns, as from the database.
            return _Result([{k: v for k, v in TEAM_ROW.items() if k in sql}])
        return _Result([])


@pytest.mark.asyncio
async def test_team_detail_has_the_limits_of_the_whole_team(user_client: AsyncClient):
    app.dependency_overrides[get_litellm_db] = lambda: _FakeSession()
    app.dependency_overrides[get_db] = lambda: _FakeSession()
    with patch("app.api.teams.applied_budgets", AsyncMock(return_value={})):
        resp = await user_client.get("/api/teams/team-1")
    assert resp.status_code == 200
    team = resp.json()["team"]
    assert (team["tpm_limit"], team["rpm_limit"]) == (900_000, 600)
    assert team["model_rpm_limit"] == {"gpt-4o": 50}
    assert team["model_tpm_limit"] is None

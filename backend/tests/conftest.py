"""Shared test fixtures for backend API tests."""

import os
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.auth.deps import get_current_user
from app.clients.litellm import LiteLLMClient, get_litellm_client
from app.config import settings
from app.db.base import CustomBase
from app.db.models.custom_benchmark_run import CustomBenchmarkRun
from app.db.models.custom_board_source import CustomBoardSource
from app.db.models.custom_board_usage_day import CustomBoardUsageDay
from app.db.models.custom_input_rule import CustomInputRule
from app.db.models.custom_member_budget_boost import CustomMemberBudgetBoost
from app.db.models.custom_model_budget import CustomModelBudget
from app.db.models.custom_model_capacity import CustomDeploymentReplicas, CustomModelCapacity, CustomModelMinute
from app.db.models.custom_model_rate_limit import CustomModelRateLimit
from app.db.models.custom_model_spend import (
    CustomModelSpend,
    CustomModelSpendDay,
    CustomModelSpendHour,
    CustomSpendBatch,
)
from app.db.models.custom_personal_budget import CustomPersonalBudgetRaise, CustomPersonalBudgetRequest
from app.db.models.custom_personal_key_rate import CustomPersonalKeyRate
from app.db.models.custom_user import CustomUser, GlobalRole
from app.db.session import get_db, get_litellm_db
from app.main import app
from app.services import litellm_entries, model_rate_limits
from app.services.benchmark_credentials import BenchmarkCredentials


@pytest.fixture
def bench_credentials():
    return BenchmarkCredentials(uuid.uuid4())


# ─── Mock Users ───────────────────────────────────────────────


def _make_user(user_id: str = "user001", role: GlobalRole = GlobalRole.USER) -> CustomUser:
    user = CustomUser(
        user_id=user_id,
        email=f"{user_id}@example.com",
        display_name=f"Test {user_id}",
        global_role=role,
    )
    return user


@pytest.fixture
def regular_user() -> CustomUser:
    return _make_user("user001", GlobalRole.USER)


@pytest.fixture
def super_user() -> CustomUser:
    return _make_user("admin001", GlobalRole.SUPER_USER)


# ─── Mock LiteLLM Client ─────────────────────────────────────


@pytest.fixture(autouse=True)
def stored_entry(monkeypatch):
    """LiteLLM's database has no entry, unless a test says so here. No test asks a real one."""
    stored = AsyncMock(return_value=None)
    monkeypatch.setattr(litellm_entries, "stored_entry", stored)
    return stored


@pytest.fixture
def mock_litellm() -> MagicMock:
    client = MagicMock(spec=LiteLLMClient)
    client.inventory_namespace = uuid.uuid4().hex
    # Default returns for common methods
    client.get_user_info = AsyncMock(
        return_value={
            "user_info": {"user_id": "user001", "spend": 5.0, "max_budget": 100.0},
            "teams": [
                {
                    "team_id": "team-1",
                    "team_alias": "Alpha Team",
                    "max_budget": 500.0,
                    "spend": 120.0,
                    "budget_duration": "30d",
                    "budget_reset_at": "2026-04-01T00:00:00Z",
                    "models": ["gpt-4o", "claude-sonnet"],
                    "members": ["user001", "user002"],
                    "admins": ["admin001"],
                },
            ],
        }
    )
    client.create_user = AsyncMock(return_value={"user_id": "user001"})
    client.list_teams = AsyncMock(
        return_value=[
            {
                "team_id": "team-1",
                "team_alias": "Alpha Team",
                "max_budget": 500.0,
                "spend": 120.0,
                "models": ["gpt-4o", "claude-sonnet"],
                "members": ["user001", "user002"],
                "admins": ["admin001"],
            },
            {
                "team_id": "team-2",
                "team_alias": "Beta Team",
                "max_budget": 200.0,
                "spend": 50.0,
                "models": ["gpt-4o-mini"],
                "members": ["user002"],
                "admins": ["admin001"],
            },
        ]
    )
    client.get_team_info = AsyncMock(
        return_value={
            "team_info": {
                "team_id": "team-1",
                "team_alias": "Alpha Team",
                "max_budget": 500.0,
                "spend": 120.0,
                "budget_duration": "30d",
                "budget_reset_at": "2026-04-01T00:00:00Z",
                "models": ["gpt-4o", "claude-sonnet"],
                "members": ["user001", "user002"],
                "admins": ["admin001"],
            },
        }
    )
    client.list_keys = AsyncMock(
        return_value=[
            {
                "token": "sk-abc123xxxxxxxxxxxx",
                "key_alias": "user001-team-1",
                "team_id": "team-1",
                "user_id": "user001",
                "spend": 10.0,
                "max_budget": 50.0,
                "models": ["gpt-4o"],
                "created_at": "2026-01-15T10:00:00Z",
            },
        ]
    )
    client.generate_key = AsyncMock(
        return_value={
            "token": "sk-new-key-xxxxxxxxxxxx",
            "key_alias": "my-new-key",
            "team_id": "team-1",
            "user_id": "user001",
        }
    )
    client.get_key_info = AsyncMock(
        return_value={
            "info": {"user_id": "user001", "team_id": "team-1"},
        }
    )
    client.delete_key = AsyncMock(return_value={"deleted": True})
    client.add_team_member = AsyncMock(return_value={"status": "ok"})
    client.get_model_info = AsyncMock(
        return_value=[
            {"model_name": "gpt-4o", "litellm_params": {"model": "gpt-4o"}},
        ]
    )
    return client


# ─── Mock DB Session ──────────────────────────────────────────


@pytest.fixture
def mock_db() -> AsyncMock:
    session = AsyncMock()
    # AsyncSession.scalars returns a synchronous ScalarResult.
    session.scalars.return_value = MagicMock()
    session.scalars.return_value.all.return_value = []
    session.add = MagicMock()
    session.flush = AsyncMock()
    session.delete = AsyncMock()
    return session


@pytest.fixture(autouse=True)
def _no_common_pod_labels():
    """Deploy, re-apply and recipe preview read the common pod label rules from portal
    settings; a test that does not patch its own sees none (its mock DB would answer
    that query with the rows it set up for something else)."""
    copy = AsyncMock(return_value={"common_labels": None, "common_annotations": None})
    with (
        patch("app.api.model_deployments.load_deployment_copy", copy),
        patch("app.api.serving_recipes.load_deployment_copy", copy),
    ):
        yield


# ─── Test Client Factory ─────────────────────────────────────


@pytest.fixture
def client_for_user(mock_litellm: MagicMock, mock_db: AsyncMock):
    """Factory fixture: returns a function that creates a test client with a specific user."""

    def _make_client(user: CustomUser) -> AsyncClient:
        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[get_litellm_client] = lambda: mock_litellm
        app.dependency_overrides[get_db] = lambda: mock_db
        return AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        )

    yield _make_client
    app.dependency_overrides.clear()


@pytest.fixture
def user_client(client_for_user, regular_user) -> AsyncClient:
    """Pre-configured client authenticated as regular user."""
    return client_for_user(regular_user)


@pytest.fixture
def admin_client(client_for_user, super_user) -> AsyncClient:
    """Pre-configured client authenticated as super user."""
    return client_for_user(super_user)


@pytest.fixture
def db_rows(mock_db) -> dict:
    """Rows ``mock_db.get(Model, id)`` finds, keyed by ``(Model, id)``.

    An llm-d release that is not here is not found (None), as in the database. Any other
    lookup answers the way the test set ``mock_db.get`` up (its ``return_value``).
    """
    from unittest.mock import DEFAULT

    from app.db.models.custom_llmd_release import CustomLlmdRelease

    rows: dict = {}

    def _get(model, key, *args, **kwargs):
        if isinstance(key, str):
            try:
                key = uuid.UUID(key)
            except ValueError:
                pass
        if (model, key) in rows:
            return rows[(model, key)]
        return None if model is CustomLlmdRelease else DEFAULT

    mock_db.get.side_effect = _get
    return rows


@pytest.fixture
def default_release_v11(monkeypatch, db_rows):
    """A seeded llm-d v1.1.0 release standing in for the default release. The mock DB finds it by id."""
    from app.db.models.custom_llmd_release import CustomLlmdRelease
    from app.services import llmd_releases

    release = CustomLlmdRelease(
        id=uuid.uuid4(), name="llm-d-v1.1.0", chart_repo="oci://ghcr.io/llm-d/charts",
        chart_name="llm-d-router-standalone", chart_version="v1.1.0", feature_set="router-v1",
        epp_registry="ghcr.io", epp_repository="llm-d/llm-d-router-endpoint-picker", epp_tag="v1.1.0",
        envoy_repository="docker.io/envoyproxy/envoy", envoy_tag="distroless-v1.40.2",
        sidecar_repository="ghcr.io/llm-d/llm-d-router-disagg-sidecar", sidecar_tag="v1.1.0",
        sidecar_args=["--port=8000"], is_default=True, archived=False,
    )

    async def _default(db):
        return release

    monkeypatch.setattr(llmd_releases, "default_release", _default)
    db_rows[(CustomLlmdRelease, release.id)] = release
    return release


@pytest.fixture
def llmd_trial(monkeypatch):
    """``router-v1`` holds, for this test, a feature that exists only in the tests (tests/llmd_trial.py):
    it adds chart values, needs two images and chart v1.1.0, names plugins and sets the picker."""
    from app.services import llmd_features
    from tests.llmd_trial import trial_set

    fs = trial_set()
    monkeypatch.setitem(llmd_features.FEATURE_SETS, fs.name, fs)
    return fs


@pytest.fixture
def no_llmd_conversion():
    """Saving an edit or an admin's re-apply of a recipe also moves a single-pool deployment without
    a router onto llm-d (tests/test_router_convert.py). Put it on a single test, with
    ``@pytest.mark.usefixtures``, whose save or diff is about something else and whose mocks have no
    llm-d release; never on a whole module, so a new test of those saves sees the conversion."""
    with patch("app.api.model_deployments._convertible", return_value=False):
        yield


@pytest.fixture
def llmd_router_env(mock_db, default_release_v11):
    """A deploy records the default llm-d release and gets its own router: no stack holds the
    router's name yet, and Argo CD is not reached. Yields the ``apply_stack`` mock."""
    mock_db.scalar = AsyncMock(return_value=None)
    with patch("app.services.llmd_stacks.apply_stack", AsyncMock()) as apply_stack:
        yield apply_stack


# ─── Limits and budgets of the gateway ────────────────────────

KEY1, KEY2, KEY3 = "1" * 64, "2" * 64, "3" * 64

_LITELLM_LIMITS = (
    "max_budget float8, spend float8 DEFAULT 0, tpm_limit bigint, rpm_limit bigint, "
    "budget_duration text, budget_reset_at timestamp"
)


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
    """A real PostgreSQL with the tables of the limits and budgets, and a few of LiteLLM's. Nothing stays."""
    url = os.environ.get("RATE_LIMIT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set RATE_LIMIT_TEST_DATABASE_URL to a throwaway PostgreSQL to exercise the queries")
    engine = create_async_engine(url)
    async with engine.connect() as conn:
        # Every commit in the code under test lands in this outer transaction, which is rolled back.
        outer = await conn.begin()
        for table in (
            CustomModelRateLimit, CustomModelBudget, CustomModelSpend, CustomModelSpendDay, CustomModelSpendHour,
            CustomSpendBatch, CustomMemberBudgetBoost, CustomModelMinute, CustomModelCapacity,
            CustomInputRule, CustomPersonalBudgetRaise, CustomPersonalBudgetRequest,
            CustomPersonalKeyRate, CustomBoardSource, CustomBoardUsageDay,
        ):
            await conn.run_sync(table.__table__.create, checkfirst=True)
        for statement in (
            'CREATE TEMP TABLE "LiteLLM_VerificationToken"'
            "(token text, key_alias text, user_id text, team_id text, metadata jsonb, models text[],"
            f" {_LITELLM_LIMITS})",
            'CREATE TEMP TABLE "LiteLLM_TeamTable"(team_id text, team_alias text, metadata jsonb, models text[],'
            f" members text[], admins text[], access_group_ids text[], {_LITELLM_LIMITS})",
            'CREATE TEMP TABLE "LiteLLM_TeamMembership"'
            "(user_id text, team_id text, spend float8 DEFAULT 0, budget_id text)",
            f'CREATE TEMP TABLE "LiteLLM_BudgetTable"(budget_id text, {_LITELLM_LIMITS}, updated_at timestamp, '
            "allowed_models text[] DEFAULT '{}', model_max_budget jsonb)",
            'ALTER TABLE "LiteLLM_BudgetTable" DROP COLUMN spend',
            'CREATE TEMP TABLE "LiteLLM_UserTable"'
            "(user_id text PRIMARY KEY, user_email text, models text[], teams text[], metadata jsonb,"
            f" {_LITELLM_LIMITS})",
            'CREATE TEMP TABLE "LiteLLM_AccessGroupTable"'
            "(access_group_id text, access_group_name text, access_model_names text[])",
            "CREATE TEMP TABLE custom_users(user_id text, email text, display_name text, litellm_user_id text)",
            "CREATE TEMP TABLE custom_portal_settings"
            "(key varchar(128) PRIMARY KEY, value text, updated_at timestamptz DEFAULT now(), updated_by text)",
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


@pytest.fixture
async def servings(db):
    """``db`` with the deployments, their validations and everything their rows point at."""
    wanted, tables = [CustomDeploymentReplicas.__table__, CustomBenchmarkRun.__table__], set()
    while wanted:
        table = wanted.pop()
        if table not in tables:
            tables.add(table)
            wanted += [key.column.table for key in table.foreign_keys]
    connection = await db.connection()
    await connection.run_sync(CustomBase.metadata.create_all, tables=list(tables))
    return db


@pytest.fixture
def gateway(client, monkeypatch):
    """``client`` with the shared key of the inference gateway."""
    monkeypatch.setattr(settings, "external_api_key", "shared")
    monkeypatch.setattr(model_rate_limits, "_served", None)
    monkeypatch.setattr(model_rate_limits, "_read_again_at", float("-inf"))
    client.headers["X-Api-Key"] = "shared"
    return client

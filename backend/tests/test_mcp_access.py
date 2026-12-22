"""The admin MCP can give a model to a model access group, a unified access group or one user."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import httpx
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from app.mcp import access, tools
from app.services.user_provisioning import PREGRANT_MARKER
from tests.test_access_groups_api import MODEL_INFO, FakeLiteLLMDB, _portal_db

UNIFIED = [
    {
        "access_group_id": "ag-1",
        "access_group_name": "research",
        "access_model_names": ["glm"],
        "assigned_teams": [{"id": "team-a", "name": "Team A"}],
        "assigned_keys": [],
    },
    {
        "access_group_id": "ag-2",
        "access_group_name": "dup",
        "access_model_names": [],
        "assigned_teams": [],
        "assigned_keys": [],
    },
    {
        "access_group_id": "ag-3",
        "access_group_name": "dup",
        "access_model_names": [],
        "assigned_teams": [],
        "assigned_keys": [],
    },
]


@pytest.fixture
def env(monkeypatch, mock_db, mock_litellm, super_user):
    """Tools as the super user. LiteLLM users: USER001 has reasoning, USER002 gpt-oss, USER003 everything."""
    litellm_db = FakeLiteLLMDB(
        {"USER001": ["reasoning"], "USER002": ["gpt-oss"], "USER003": ["all-proxy-models", "reasoning"]}
    )

    @asynccontextmanager
    async def portal_session():
        yield mock_db

    @asynccontextmanager
    async def litellm_session():
        yield litellm_db

    monkeypatch.setattr(tools, "async_session_factory", portal_session)
    monkeypatch.setattr(tools, "require_mcp_super_user", AsyncMock(return_value=super_user))
    monkeypatch.setattr(access, "get_litellm_client", lambda: mock_litellm)
    monkeypatch.setattr(access, "litellm_session_factory", litellm_session)
    _portal_db(mock_db)
    mock_db.commit = AsyncMock()
    mock_litellm.get_model_info = AsyncMock(return_value=MODEL_INFO)
    for name in ("create_access_group", "update_access_group", "update_user", "create_user"):
        setattr(mock_litellm, name, AsyncMock(return_value={}))
    mock_litellm.list_unified_access_groups = AsyncMock(return_value=UNIFIED)
    mock_litellm.update_unified_access_group = AsyncMock(
        side_effect=lambda group_id, *, access_model_names: {
            **next(g for g in UNIFIED if g["access_group_id"] == group_id),
            "access_model_names": access_model_names,
        }
    )
    return mock_litellm


# ─── model access groups (model_info.access_groups) ───────────────────────────


async def test_adds_a_model_to_a_model_access_group(env):
    result = await tools.add_model_to_model_access_group("qwen", "reasoning")

    env.update_access_group.assert_awaited_once_with("reasoning", ["glm", "gpt-oss", "qwen"])
    assert result == {
        "group": "reasoning",
        "model_name": "qwen",
        "status": "added",
        "models": ["glm", "gpt-oss", "qwen"],
    }


async def test_a_model_already_in_the_group_changes_nothing(env):
    result = await tools.add_model_to_model_access_group("glm", "reasoning")

    assert result["status"] == "already"
    env.update_access_group.assert_not_awaited()


async def test_a_missing_group_is_created_only_when_asked(env):
    with pytest.raises(ToolError, match="create_if_missing"):
        await tools.add_model_to_model_access_group("qwen", "coding")
    env.create_access_group.assert_not_awaited()

    result = await tools.add_model_to_model_access_group("qwen", "coding", create_if_missing=True)

    env.create_access_group.assert_awaited_once_with("coding", ["qwen"])
    assert result["status"] == "created"


async def test_a_config_model_cannot_join_a_model_access_group(env):
    with pytest.raises(ToolError, match="config.yaml"):
        await tools.add_model_to_model_access_group("cfg-model", "reasoning")


async def test_removes_a_model_from_a_model_access_group(env):
    result = await tools.remove_model_from_model_access_group("glm", "reasoning")

    env.update_access_group.assert_awaited_once_with("reasoning", ["gpt-oss"])
    assert result["status"] == "removed" and result["models"] == ["gpt-oss"]


async def test_the_last_model_is_not_removed_from_a_group(env):
    env.get_model_info = AsyncMock(
        return_value=[{"model_name": "qwen", "model_info": {"db_model": True, "access_groups": ["solo"]}}]
    )

    with pytest.raises(ToolError, match="delete the group"):
        await tools.remove_model_from_model_access_group("qwen", "solo")


async def test_lists_model_access_groups_with_their_users(env):
    result = await tools.list_model_access_groups()

    reasoning = next(g for g in result["groups"] if g["name"] == "reasoning")
    assert [m["model_name"] for m in reasoning["models"]] == ["glm", "gpt-oss"] and reasoning["user_count"] == 2


# ─── unified access groups (LiteLLM_AccessGroupTable) ─────────────────────────


@pytest.mark.parametrize("ref", ["research", "ag-1"])
async def test_adds_a_model_to_a_unified_access_group_by_name_or_id(env, ref):
    result = await tools.add_model_to_unified_access_group(ref, "qwen")

    env.update_unified_access_group.assert_awaited_once_with("ag-1", access_model_names=["glm", "qwen"])
    assert result == {
        "access_group_id": "ag-1",
        "access_group_name": "research",
        "model_name": "qwen",
        "status": "added",
        "models": ["glm", "qwen"],
        "assigned_teams": ["Team A"],
    }


async def test_a_model_already_in_a_unified_group_changes_nothing(env):
    assert (await tools.add_model_to_unified_access_group("research", "glm"))["status"] == "already"
    env.update_unified_access_group.assert_not_awaited()


@pytest.mark.parametrize(
    ("ref", "model", "match"),
    [("research", "no-such-model", "unknown model"), ("nope", "qwen", "404"), ("dup", "qwen", "ag-2, ag-3")],
)
async def test_unified_group_refusals_write_nothing(env, ref, model, match):
    with pytest.raises(ToolError, match=match):
        await tools.add_model_to_unified_access_group(ref, model)

    env.update_unified_access_group.assert_not_awaited()


async def test_removes_a_model_from_a_unified_access_group(env):
    result = await tools.remove_model_from_unified_access_group("research", "glm")

    env.update_unified_access_group.assert_awaited_once_with("ag-1", access_model_names=[])
    assert result["status"] == "removed"


async def test_a_litellm_refusal_is_a_tool_error(env):
    request = httpx.Request("PUT", "http://litellm/v1/access_group/ag-1")
    response = httpx.Response(403, json={"detail": {"error": "Only proxy admins"}}, request=request)
    env.update_unified_access_group = AsyncMock(
        side_effect=httpx.HTTPStatusError("403", request=request, response=response)
    )

    with pytest.raises(ToolError, match="Only proxy admins"):
        await tools.add_model_to_unified_access_group("research", "qwen")


async def test_lists_unified_access_groups(env):
    result = await tools.list_unified_access_groups()

    assert result["groups"][0] == {
        "access_group_id": "ag-1",
        "access_group_name": "research",
        "models": ["glm"],
        "assigned_teams": ["Team A"],
        "assigned_key_count": 0,
    }


# ─── one user's personal grant (LiteLLM_UserTable.models) ─────────────────────


async def test_grants_a_model_to_a_user(env):
    result = await tools.grant_model_to_user("user002", "qwen")

    env.update_user.assert_awaited_once_with("USER002", models=["gpt-oss", "qwen"])
    assert result["status"] == "granted" and result["user_id"] == "USER002"
    assert result["models"] == ["gpt-oss", "qwen"]


async def test_a_user_with_every_model_needs_no_grant(env):
    assert (await tools.grant_model_to_user("USER003", "qwen"))["status"] == "already_all"
    env.update_user.assert_not_awaited()


async def test_a_model_access_group_can_be_granted_too(env):
    await tools.grant_model_to_user("USER002", "reasoning")

    env.update_user.assert_awaited_once_with("USER002", models=["gpt-oss", "reasoning"])


async def test_an_unknown_user_is_granted_only_when_asked(env):
    with pytest.raises(ToolError, match="allow_pregrant"):
        await tools.grant_model_to_user("NEWBIE", "qwen")
    env.create_user.assert_not_awaited()

    result = await tools.grant_model_to_user("NEWBIE", "qwen", allow_pregrant=True)

    env.create_user.assert_awaited_once_with("NEWBIE", None, models=["qwen"], metadata={PREGRANT_MARKER: True})
    assert result["status"] == "pregranted"


async def test_a_signed_in_user_without_a_litellm_row_gets_one(env, mock_db):
    _portal_db(mock_db, {"USER009": {"display_name": "새 사용자", "email": "u9@example.com"}})

    result = await tools.grant_model_to_user("USER009", "qwen")

    env.create_user.assert_awaited_once_with(
        "USER009", "u9@example.com", models=["qwen"], metadata={PREGRANT_MARKER: True}
    )
    assert result["status"] == "pregranted"


@pytest.mark.parametrize(
    ("user", "model", "match"), [("USER002", "no-such-model", "unknown"), ("bad id!", "qwen", "user")]
)
async def test_grant_refusals_write_nothing(env, user, model, match):
    with pytest.raises(ToolError, match=match):
        await tools.grant_model_to_user(user, model)

    env.update_user.assert_not_awaited()
    env.create_user.assert_not_awaited()


async def test_revokes_a_model_from_a_user(env):
    result = await tools.revoke_model_from_user("USER001", "reasoning")

    env.update_user.assert_awaited_once_with("USER001", models=["no-default-models"])
    assert result["status"] == "revoked" and result["personal_access"] == "none"


async def test_revoking_what_was_not_granted_changes_nothing(env):
    assert (await tools.revoke_model_from_user("USER002", "qwen"))["status"] == "not_granted"
    env.update_user.assert_not_awaited()


async def test_one_model_cannot_be_revoked_from_an_all_models_grant(env):
    with pytest.raises(ToolError, match="every model"):
        await tools.revoke_model_from_user("USER003", "qwen")

    env.update_user.assert_not_awaited()


# ─── who can call a model ─────────────────────────────────────────────────────


async def test_model_access_shows_groups_users_and_unified_groups(env):
    result = await tools.get_model_access("glm")

    assert result["model_access_groups"] == ["reasoning"]
    assert {u["user_id"]: u["via"] for u in result["users"]} == {
        "USER001": ["reasoning"],
        "USER003": ["all", "reasoning"],
    }
    assert result["unified_access_groups"] == [
        {"access_group_id": "ag-1", "access_group_name": "research", "assigned_teams": ["Team A"]}
    ]
    assert result["teams"] == []


@pytest.mark.parametrize(
    ("models", "via"),
    [
        ([], ["all"]),
        (["all-proxy-models"], ["all"]),
        (["glm", "reasoning"], ["direct", "reasoning"]),
        (["reasoning"], ["reasoning"]),
    ],
)
def test_how_a_team_reaches_a_model(models, via):
    assert access._team_via({"models": models}, ["glm", "reasoning", "all-proxy-models"]) == via


# ─── registration ─────────────────────────────────────────────────────────────


async def test_the_access_tools_are_registered_with_their_effects():
    server = MCPServer("t")
    tools.register_tools(server)
    listed = {t.name: t for t in await server.list_tools()}

    for name in ("list_model_access_groups", "list_unified_access_groups", "get_model_access"):
        assert listed[name].annotations.read_only_hint is True
    for name in (
        "add_model_to_model_access_group",
        "remove_model_from_model_access_group",
        "add_model_to_unified_access_group",
        "remove_model_from_unified_access_group",
        "grant_model_to_user",
        "revoke_model_from_user",
    ):
        assert listed[name].annotations.read_only_hint is False

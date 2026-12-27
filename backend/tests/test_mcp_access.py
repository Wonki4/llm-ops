"""The admin MCP can give a model to a model access group, a unified access group or one user."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import httpx
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import text

from app.mcp import access, tools
from app.services.personal_access import PREGRANT_MARKER
from tests.test_access_groups_api import a_litellm, groups_for_later, out_of_litellm, three_people, value
from tests.test_group_members import people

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
async def env(monkeypatch, db, servings, super_user):
    """Tools as the super user. LiteLLM users: USER001 has reasoning, USER002 gpt-oss, USER003 everything."""
    await three_people(db)
    litellm = a_litellm()

    @asynccontextmanager
    async def session():
        yield db

    monkeypatch.setattr(tools, "async_session_factory", session)
    monkeypatch.setattr(tools, "require_mcp_super_user", AsyncMock(return_value=super_user))
    monkeypatch.setattr(access, "get_litellm_client", lambda: litellm)
    monkeypatch.setattr(access, "litellm_session_factory", session)
    litellm.list_unified_access_groups = AsyncMock(return_value=UNIFIED)
    litellm.update_unified_access_group = AsyncMock(
        side_effect=lambda group_id, *, access_model_names: {
            **next(g for g in UNIFIED if g["access_group_id"] == group_id),
            "access_model_names": access_model_names,
        }
    )
    return litellm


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


async def test_a_group_without_models_left_gets_one_without_being_made_again(env, db):
    await value(db, "lost")

    result = await tools.add_model_to_model_access_group("qwen", "lost")

    env.create_access_group.assert_awaited_once_with("lost", ["qwen"])
    assert result["status"] == "added" and result["models"] == ["qwen"]


async def test_a_config_model_cannot_join_a_model_access_group(env):
    with pytest.raises(ToolError, match="config.yaml"):
        await tools.add_model_to_model_access_group("cfg-model", "reasoning")


async def test_removes_a_model_from_a_model_access_group(env):
    result = await tools.remove_model_from_model_access_group("glm", "reasoning")

    env.update_access_group.assert_awaited_once_with("reasoning", ["gpt-oss"])
    assert result["status"] == "removed" and result["models"] == ["gpt-oss"]


async def test_takes_a_group_from_a_model_that_is_out_of_litellm_now(env, servings):
    await out_of_litellm(servings, away=["reasoning", "legacy"])

    result = await tools.remove_model_from_model_access_group("away", "reasoning")

    assert result["status"] == "removed" and result["models"] == ["glm", "gpt-oss"]
    assert await groups_for_later(servings) == {"away": ["legacy"]}
    assert (await tools.remove_model_from_model_access_group("away", "reasoning"))["status"] == "not_member"
    env.update_access_group.assert_not_awaited()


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


async def test_a_signed_in_user_without_a_litellm_row_gets_one(env, db):
    await db.execute(text("INSERT INTO custom_users(user_id, email) VALUES ('USER009', 'u9@example.com')"))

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
    assert result["user_count"] == 2
    # LiteLLM reads a team without a list of models as every model
    assert [(t["team_id"], t["via"]) for t in result["teams"]] == [
        ("team-x", ["all"]),
        ("team-y", ["all"]),
        ("team-z", ["all"]),
    ]


async def test_model_access_shows_the_first_of_many_people(env, db):
    await people(db, **{f"P{i:03}": ["glm"] for i in range(150)})

    result = await tools.get_model_access("glm")

    assert result["user_count"] == 152 and len(result["users"]) == 100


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

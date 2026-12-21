"""The admin MCP can change how many replicas a deployment, or one P/D pool, runs."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from app.mcp import tools
from app.services.model_deployment_manifests import k8s_resource_names
from tests.test_pd_api import _dep, _result


@pytest.fixture
def as_super_user(monkeypatch, mock_db, super_user):
    @asynccontextmanager
    async def session():
        yield mock_db

    monkeypatch.setattr(tools, "async_session_factory", session)
    monkeypatch.setattr(tools, "require_mcp_super_user", AsyncMock(return_value=super_user))
    mock_db.commit = AsyncMock()
    return mock_db


@pytest.fixture
def cluster():
    k8s = AsyncMock()
    with patch("app.api.model_deployments.k8s_for_cluster", AsyncMock(return_value=k8s)):
        yield k8s


def _serving(dep, mock_db):
    mock_db.execute = AsyncMock(return_value=_result(scalar=dep))
    return dep


async def test_scales_an_aggregated_deployment_and_reports_the_previous_count(as_super_user, cluster):
    dep = _serving(_dep(serving_mode="aggregated", pd_config=None, replicas=2), as_super_user)

    result = await tools.scale_deployment(str(dep.id), 4)

    assert result == {"deployment_id": str(dep.id), "role": "aggregated", "previous_replicas": 2, "replicas": 4}
    assert dep.replicas == 4
    cluster.scale_deployment.assert_awaited_once_with(dep.namespace, k8s_resource_names(dep)["deployment"], 4)
    as_super_user.commit.assert_awaited_once()


@pytest.mark.parametrize(("role", "previous", "other"), [("decode", 2, "prefill"), ("prefill", 1, "decode")])
async def test_scales_only_the_named_pd_pool(as_super_user, cluster, role, previous, other):
    dep = _serving(_dep(pd_config={"prefill": {"replicas": 1}, "decode": {"replicas": 2}}), as_super_user)
    untouched = dict(dep.pd_config[other])

    result = await tools.scale_deployment(str(dep.id), 0, role)

    assert result == {"deployment_id": str(dep.id), "role": role, "previous_replicas": previous, "replicas": 0}
    assert dep.pd_config[role]["replicas"] == 0 and dep.pd_config[other] == untouched
    cluster.scale_deployment.assert_awaited_once_with(dep.namespace, k8s_resource_names(dep)[f"{role}_deployment"], 0)


async def test_a_pool_without_a_stored_count_was_running_one(as_super_user, cluster):
    dep = _serving(_dep(pd_config={"decode": {"replicas": 2}}), as_super_user)

    result = await tools.scale_deployment(str(dep.id), 3, "prefill")

    assert result["previous_replicas"] == 1


@pytest.mark.parametrize(
    ("dep_kw", "role", "message"),
    [
        ({}, None, "prefill or decode"),  # a P/D deployment needs the pool
        ({"serving_mode": "aggregated", "pd_config": None}, "decode", "P/D"),  # an aggregated one has none
        ({"validation_state": "candidate"}, "decode", "validation"),  # owned by a validation job
    ],
)
async def test_refuses_without_touching_the_cluster(as_super_user, cluster, dep_kw, role, message):
    dep = _serving(_dep(**dep_kw), as_super_user)

    with pytest.raises(ToolError, match=message):
        await tools.scale_deployment(str(dep.id), 3, role)

    cluster.scale_deployment.assert_not_awaited()
    as_super_user.commit.assert_not_awaited()


async def test_a_replace_rollout_with_one_replica_is_refused(as_super_user, cluster):
    dep = _serving(
        _dep(pd_config={"prefill": {"replicas": 1}, "decode": {"replicas": 2, "runtime": {"rollout": "replace"}}}),
        as_super_user,
    )

    with pytest.raises(ToolError, match="replace"):
        await tools.scale_deployment(str(dep.id), 1, "decode")

    cluster.scale_deployment.assert_not_awaited()


async def test_a_missing_deployment_is_a_tool_error(as_super_user, cluster):
    as_super_user.execute = AsyncMock(return_value=_result(scalar=None))

    with pytest.raises(ToolError, match="404"):
        await tools.scale_deployment("00000000-0000-0000-0000-000000000000", 2)


async def test_the_tool_schema_bounds_the_count_and_names_the_pools():
    server = MCPServer("t")
    tools.register_tools(server)

    tool = {t.name: t for t in await server.list_tools()}["scale_deployment"]
    props = tool.input_schema["properties"]

    assert tool.annotations.read_only_hint is False
    assert props["replicas"]["minimum"] == 0
    assert tool.input_schema["required"] == ["deployment_id", "replicas"]
    assert "prefill" in str(props["role"]) and "decode" in str(props["role"]) and "router" not in str(props["role"])

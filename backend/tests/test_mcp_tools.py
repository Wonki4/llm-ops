"""Portal MCP read-only tools: same data as the REST routes, super users only."""

import dataclasses
import json
import logging
import types
import uuid
from contextlib import asynccontextmanager, contextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest
from kubernetes_asyncio.client.exceptions import ApiException
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import DBAPIError

from app.api import gpu_profiles, k8s_clusters, model_deployments, serving_overview, serving_recipes, storages
from app.auth.jwt import TokenPayload
from app.clients.k8s import K8sNotConfigured
from app.db.models.custom_serving_recipe import CustomServingRecipe
from app.services import llmd_features
from app.db.models.custom_user import GlobalRole
from app.mcp import serving, tools
from app.services.user_provisioning import IdentityMismatchError

PHASE1_TOOLS = {
    "whoami", "list_clusters", "list_gpu_types", "list_gpu_profiles", "list_storages", "get_storage",
    "list_recipes", "get_recipe", "list_deployments", "get_deployment", "get_deployment_events",
    "serving_overview",
}

ID = str(uuid.uuid4())

# tool call -> (route module, route function name, kwargs the route must receive besides user/db)
WIRING = [
    (lambda: tools.list_clusters(), k8s_clusters, "list_clusters", {}),
    (lambda: tools.list_gpu_types(), gpu_profiles, "list_gpu_types", {}),
    (lambda: tools.list_gpu_profiles(ID), gpu_profiles, "list_gpu_profiles", {"cluster_id": ID}),
    (lambda: tools.list_storages(), storages, "list_storages", {"kind": None, "q": None}),
    (lambda: tools.get_storage(ID), storages, "get_storage", {"storage_id": ID}),
    (lambda: tools.list_recipes(), serving_recipes, "list_recipes", {}),
    (lambda: tools.get_recipe(ID), serving_recipes, "get_recipe", {"recipe_id": ID}),
    (lambda: tools.list_deployments(), model_deployments, "list_deployments", {}),
    (lambda: tools.get_deployment(ID), model_deployments, "get_deployment", {"deployment_id": ID}),
    (
        lambda: tools.get_deployment_events(ID, limit=7),
        model_deployments,
        "list_deployment_events",
        {"deployment_id": ID, "limit": 7},
    ),
    (lambda: tools.serving_overview(), serving_overview, "serving_overview", {}),
]
ALL_CALLS = [w[0] for w in WIRING] + [
    lambda: tools.whoami(), lambda: tools.preview_recipe(None), lambda: tools.create_recipe(None),
    lambda: tools.update_recipe(ID, {"description": "updated"}),
    lambda: tools.deploy_from_recipe(ID, None), lambda: tools.preview_deployment_from_recipe(ID, None),
    lambda: tools.preview_deployment_recipe_patch(ID, {}), lambda: tools.apply_deployment_recipe_patch(ID, {}, "test"),
    lambda: tools.get_rollout_status(ID), lambda: tools.get_deployment_diagnostics(ID, "decode"),
    lambda: tools.smoke_test_deployment(ID, {}), lambda: tools.retry_aggregated_router(ID),
    lambda: tools.scale_deployment(ID, 2),
    lambda: tools.delete_deployment(ID, "llama"), lambda: tools.preview_model_registration(ID),
    lambda: tools.register_model(ID, 0.1, 0.2, 0.05), lambda: tools.unregister_model(ID),
    lambda: tools.list_model_prices(), lambda: tools.test_model_connection(ID),
    lambda: tools.list_model_access_groups(), lambda: tools.add_model_to_model_access_group("m", "g"),
    lambda: tools.remove_model_from_model_access_group("m", "g"), lambda: tools.list_unified_access_groups(),
    lambda: tools.add_model_to_unified_access_group("g", "m"),
    lambda: tools.remove_model_from_unified_access_group("g", "m"),
    lambda: tools.grant_model_to_user("USER001", "m"), lambda: tools.revoke_model_from_user("USER001", "m"),
    lambda: tools.get_model_access("m"),
]


@pytest.fixture(autouse=True)
def _default_release(default_release_v11):
    """Saving a recipe reads the default llm-d release."""


def _result(scalar=None, all_rows=None):
    r = MagicMock()
    r.scalar_one_or_none.return_value = scalar
    r.scalars.return_value.all.return_value = all_rows or []
    return r


ROUTER = llmd_features.default_router("aggregated", "router-v1")


def _recipe(**kw):
    base = dict(
        id=uuid.uuid4(), name="r1", description=None, model_path="/w/llama", image="vllm:latest",
        gpu_count=1, gpu_resource_key="nvidia.com/gpu", cpu_request=None, cpu_limit=None,
        memory_request=None, memory_limit=None, node_selector=None, tolerations=None,
        storages=[], vllm_extra_args=["--tensor-parallel-size", "2"],
        env={"HF_HUB_OFFLINE": "1"}, engine="vllm", engine_args=None, pd_config=None,
        created_by=None, updated_by=None, created_at=None, updated_at=None,
    )
    base.update(kw)
    return types.SimpleNamespace(**base)


@pytest.fixture
def as_caller(monkeypatch, mock_db):
    """Tools open `mock_db` as their session and see `user` as the verified caller."""

    @asynccontextmanager
    async def session():
        yield mock_db

    monkeypatch.setattr(tools, "async_session_factory", session)
    mock_db.commit = AsyncMock()

    def _as(user=None, *, error: ToolError | None = None) -> AsyncMock:
        gate = AsyncMock(return_value=user, side_effect=error)
        monkeypatch.setattr(tools, "require_mcp_super_user", gate)
        return gate

    return _as


async def test_registers_serving_tools_with_correct_write_annotations():
    server = MCPServer("t")
    tools.register_tools(server)

    listed = await server.list_tools()

    reads = PHASE1_TOOLS | {
        "preview_recipe", "preview_deployment_from_recipe", "preview_deployment_recipe_patch",
        "get_rollout_status", "get_deployment_diagnostics", "preview_model_registration", "list_model_prices",
        "preview_recipe_validation", "list_recipe_validations", "get_recipe_validation",
        "get_recipe_search_guide", "get_recipe_search_context", "preview_recipe_validation_candidate",
        "list_model_access_groups", "list_unified_access_groups", "get_model_access",
    }
    writes = {
        "create_recipe", "update_recipe", "deploy_from_recipe", "apply_deployment_recipe_patch",
        "retry_aggregated_router", "smoke_test_deployment", "scale_deployment",
        "register_model", "unregister_model", "delete_deployment", "test_model_connection",
        "start_recipe_validation", "cancel_recipe_validation", "add_recipe_validation_candidate",
        "explain_recipe_validation_attempt", "finish_recipe_search",
        "add_model_to_model_access_group", "remove_model_from_model_access_group",
        "add_model_to_unified_access_group", "remove_model_from_unified_access_group",
        "grant_model_to_user", "revoke_model_from_user",
    }
    assert {t.name for t in listed if t.annotations.read_only_hint} == reads
    assert {t.name for t in listed if not t.annotations.read_only_hint} == writes


async def test_list_recipes_equals_rest_route_output(as_caller, mock_db, super_user):
    as_caller(super_user)
    mock_db.execute = AsyncMock(return_value=_result(all_rows=[_recipe(), _recipe(name="r2")]))

    tool_out = await tools.list_recipes()
    rest_out = await serving_recipes.list_recipes(user=super_user, db=mock_db)

    assert tool_out == rest_out
    assert tool_out["recipes"][0]["env"] == {"HF_HUB_OFFLINE": "1"}  # shown as the UI shows it
    mock_db.commit.assert_awaited()


async def test_update_standalone_recipe_merges_only_requested_fields(as_caller, mock_db, super_user):
    as_caller(super_user)
    recipe = _recipe(engine_args={"max-model-len": 4096, "seed": 7}, router=ROUTER)
    mock_db.get.return_value = recipe
    mock_db.execute.return_value = _result(scalar=recipe)
    saved = await tools.update_recipe(str(recipe.id), {
        "engine_args": {"max-model-len": 8192},
        "env": {"HF_HUB_OFFLINE": None, "LOG_LEVEL": "info"},
        "vllm_extra_args": ["--enforce-eager"],
    })
    mock_db.get.assert_awaited_once_with(CustomServingRecipe, recipe.id, with_for_update=True)
    assert saved["engine_args"] == {"max-model-len": 8192, "seed": 7}
    assert saved["env"] == {"LOG_LEVEL": "info"} and saved["vllm_extra_args"] == ["--enforce-eager"]
    assert saved["name"] == recipe.name and saved["router"] == ROUTER
    assert saved["updated_by"] == super_user.user_id and "warnings" in saved
    mock_db.commit.assert_awaited_once()


@pytest.mark.parametrize(("old_id", "patch", "expected"), [
    ("Qwen/custom", {"model_path": "Qwen/new"}, "Qwen/custom"),
    (None, {"model_path": "Qwen/new"}, "Qwen/new"),
    ("Qwen/custom", {"hf_repo_id": None}, "Qwen/original"),
    ("Qwen/custom", {"hf_repo_id": None, "model_path": "/weights"}, None),
    (None, {"description": "updated"}, None),
])
async def test_update_recipe_repo_id(as_caller, mock_db, super_user, old_id, patch, expected):
    as_caller(super_user)
    recipe = _recipe(model_path="Qwen/original", hf_repo_id=old_id)
    mock_db.get.return_value = recipe
    mock_db.execute.return_value = _result(scalar=recipe)
    saved = await tools.update_recipe(str(recipe.id), patch)
    assert saved["hf_repo_id"] == expected


async def test_update_recipe_switches_mode_and_preserves_other_pool(as_caller, mock_db, super_user):
    as_caller(super_user)
    recipe = _recipe(vllm_extra_args=None)
    mock_db.get.return_value = recipe
    mock_db.execute.return_value = _result(scalar=recipe)
    rid = str(recipe.id)
    pd = await tools.update_recipe(rid, {"serving_mode": "pd", "pd_config": {"prefill": {"gpu_count": 2}}})
    updated = await tools.update_recipe(rid, {"pd_config": {"decode": {"gpu_count": 3}}})
    assert updated["pd_config"]["prefill"] == pd["pd_config"]["prefill"]
    assert updated["pd_config"]["decode"]["gpu_count"] == 3
    assert (await tools.update_recipe(rid, {"serving_mode": "aggregated"}))["pd_config"] is None


@pytest.mark.parametrize(("patch", "error"), [
    ({"id": ID}, "Unknown recipe fields"),
    ({"image": None}, "image"),
    ({"gpu_count": -1}, "gpu_count"),
    ({"hf_repo_id": "/not/a/repo"}, "owner/model"),
    ({"name": "taken"}, "409"),
    ({"storages": [{"storage_id": ID, "mount_path": "/models"}]}, "unknown storage"),
])
async def test_update_recipe_rejects_invalid_edits_before_writing(as_caller, mock_db, super_user, patch, error):
    as_caller(super_user)
    recipe = _recipe()
    mock_db.get.return_value = recipe
    mock_db.execute.return_value = _result(scalar=_recipe(name="taken") if "name" in patch else recipe)
    with pytest.raises(ToolError, match=error):
        await tools.update_recipe(str(recipe.id), patch)
    assert recipe.updated_by is None and recipe.name == "r1"
    mock_db.flush.assert_not_awaited()
    mock_db.commit.assert_not_awaited()


async def test_update_missing_recipe(as_caller, mock_db, super_user):
    as_caller(super_user)
    mock_db.get.return_value = None
    with pytest.raises(ToolError, match="404: Recipe not found"):
        await tools.update_recipe(ID, {"description": "updated"})
    mock_db.commit.assert_not_awaited()


@pytest.mark.parametrize("call, module, name, kwargs", WIRING, ids=[w[2] for w in WIRING])
async def test_each_tool_returns_its_rest_route_output(
    as_caller, mock_db, super_user, monkeypatch, call, module, name, kwargs
):
    as_caller(super_user)
    route = AsyncMock(return_value={"from": name})
    monkeypatch.setattr(module, name, route)

    assert await call() == {"from": name}
    route.assert_awaited_once_with(**kwargs, user=super_user, db=mock_db)


async def test_get_recipe_missing_becomes_tool_error(as_caller, mock_db, super_user):
    as_caller(super_user)
    mock_db.execute = AsyncMock(return_value=_result(scalar=None))

    with pytest.raises(ToolError, match="404: Recipe not found"):
        await tools.get_recipe(ID)
    mock_db.commit.assert_not_awaited()


async def test_malformed_id_becomes_tool_error(as_caller, super_user):
    as_caller(super_user)

    with pytest.raises(ToolError, match="invalid argument"):
        await tools.get_recipe("my-recipe-name")


@pytest.mark.parametrize("call", ALL_CALLS)
async def test_non_super_user_gets_no_data(as_caller, mock_db, call):
    as_caller(error=ToolError("super user only"))
    mock_db.execute = AsyncMock()

    with pytest.raises(ToolError) as e:
        await call()

    assert str(e.value) == "super user only"
    mock_db.execute.assert_not_awaited()
    mock_db.commit.assert_not_awaited()


async def test_whoami_returns_identity(as_caller, super_user):
    as_caller(super_user)

    assert await tools.whoami() == {"user_id": "admin001", "global_role": GlobalRole.SUPER_USER.value}


# ─── what the pod log says about a failed call ────────────────


@contextmanager
def _token_of(username: str | None, claims: dict | None = None):
    """The request carries a verified token of ``username`` (or with exactly ``claims``); with neither, no token."""
    if username is None and claims is None:
        yield
        return
    if claims is None:
        claims = dataclasses.asdict(TokenPayload(sub="s", preferred_username=username, azp="portal-mcp"))
    access = AccessToken(token="t", client_id="portal-mcp", scopes=[], claims=claims)
    reset = auth_context_var.set(AuthenticatedUser(access))
    try:
        yield
    finally:
        auth_context_var.reset(reset)


def _logged(caplog) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == "app.mcp.tools"]


@pytest.fixture
def registered() -> MCPServer:
    server = MCPServer("t")
    tools.register_tools(server)
    return server


@pytest.fixture
def failed_call(registered, caplog):
    """Call a registered tool and return the one line the server logged about its failure."""

    async def call(
        name: str, arguments: dict, *, username: str | None = "admin001", claims: dict | None = None
    ) -> str:
        caplog.clear()
        with _token_of(username, claims), caplog.at_level(logging.INFO), pytest.raises(ToolError):
            await registered.call_tool(name, arguments)
        lines = [record.getMessage() for record in _logged(caplog)]
        assert len(lines) == 1, lines
        return lines[0]

    return call


async def test_a_refusal_by_a_route_is_logged_with_tool_caller_and_status(
    failed_call, as_caller, mock_db, super_user, caplog
):
    as_caller(super_user)
    mock_db.execute = AsyncMock(return_value=_result(scalar=None))

    line = await failed_call("get_recipe", {"recipe_id": ID})

    assert line.startswith("admin-mcp call failed: ")
    assert "tool=get_recipe" in line
    assert "user=ADMIN001" in line
    assert "kind=http_404" in line
    assert "reason='Recipe not found'" in line
    assert ID not in caplog.text


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (
            json.dumps({"kind": "Status", "message": 'deployments.apps is forbidden: User "portal" cannot list'}),
            """reason='Forbidden: deployments.apps is forbidden: User "portal" cannot list'""",
        ),
        (None, "reason='Forbidden'"),
        ("<html>not json</html>", "reason='Forbidden'"),
    ],
    ids=["with the cluster's message", "without a body", "with a body that is not JSON"],
)
async def test_a_kubernetes_failure_is_logged_with_what_the_cluster_said(
    failed_call, as_caller, super_user, monkeypatch, body, reason
):
    as_caller(super_user)
    error = ApiException(status=403, reason="Forbidden")
    error.body = body
    monkeypatch.setattr(model_deployments, "get_deployment", AsyncMock(side_effect=error))

    line = await failed_call("get_deployment", {"deployment_id": ID})

    assert "tool=get_deployment" in line
    assert "user=ADMIN001" in line
    assert "kind=kubernetes_403" in line
    assert line.endswith(reason)


async def test_a_cluster_that_is_not_configured_is_logged_as_such(failed_call, as_caller, super_user, monkeypatch):
    as_caller(super_user)
    error = K8sNotConfigured("APP_KUBECONFIG_PATH is empty; K8s features disabled")
    monkeypatch.setattr(gpu_profiles, "list_gpu_profiles", AsyncMock(side_effect=error))

    line = await failed_call("list_gpu_profiles", {"cluster_id": ID})

    assert "kind=k8s_not_configured" in line
    assert "reason='APP_KUBECONFIG_PATH is empty; K8s features disabled'" in line


async def test_an_invalid_argument_is_logged_without_the_argument(
    failed_call, as_caller, super_user, monkeypatch, caplog
):
    as_caller(super_user)
    error = ValueError("invalid literal for int() with base 10: 'argument-value-123'")
    monkeypatch.setattr(serving_recipes, "get_recipe", AsyncMock(side_effect=error))

    line = await failed_call("get_recipe", {"recipe_id": "argument-value-123"})

    assert "tool=get_recipe" in line
    assert "kind=invalid_argument" in line
    assert "error=ValueError" in line
    assert "argument-value-123" not in caplog.text


async def test_a_body_a_route_rejects_is_logged_by_its_field_names_only(
    failed_call, as_caller, super_user, monkeypatch, caplog
):
    class Body(BaseModel):
        gpu_count: int

    as_caller(super_user)
    with pytest.raises(ValidationError) as rejected:
        Body.model_validate({"gpu_count": "hf_secret_value"})
    monkeypatch.setattr(serving, "update_recipe", AsyncMock(side_effect=rejected.value))

    line = await failed_call("update_recipe", {"recipe_id": ID, "patch": {"gpu_count": "hf_secret_value"}})

    assert "kind=invalid_argument" in line
    assert "error=ValidationError" in line
    assert "fields=['gpu_count']" in line
    assert "hf_secret_value" not in caplog.text


async def test_a_caller_who_is_not_a_super_user_is_logged_by_the_user_of_the_token(failed_call, as_caller):
    as_caller(error=ToolError("super user only"))

    line = await failed_call("list_clusters", {}, username="user001")

    assert "tool=list_clusters" in line
    assert "user=USER001" in line
    assert "kind=refused" in line
    assert "reason='super user only'" in line


async def test_a_refusal_is_logged_with_the_kind_of_error_behind_it(failed_call, as_caller):
    refusal = ToolError("Your account needs to be verified. Contact an administrator.")
    refusal.__cause__ = IdentityMismatchError("ADMIN001")
    as_caller(error=refusal)

    line = await failed_call("list_clusters", {})

    assert "kind=refused" in line
    assert "reason='Your account needs to be verified. Contact an administrator.'" in line
    assert line.endswith("error=IdentityMismatchError")


async def test_a_failure_without_a_verified_token_is_logged_with_no_user(failed_call, as_caller):
    as_caller(error=ToolError("unauthenticated"))

    line = await failed_call("list_clusters", {}, username=None)

    assert "user=- " in line
    assert "reason='unauthenticated'" in line


async def test_a_failure_is_logged_even_when_the_token_cannot_name_the_caller(failed_call, as_caller):
    # The error being reported is the same one that keeps the caller from being read.
    as_caller(error=TypeError("TokenPayload.__init__() missing 1 required positional argument: 'sub'"))

    line = await failed_call("whoami", {}, username=None, claims={"preferred_username": "admin001"})

    assert "tool=whoami user=- kind=unexpected error=TypeError" in line


async def test_an_unexpected_error_is_logged_with_the_caller_and_its_traceback(
    failed_call, as_caller, super_user, monkeypatch, caplog
):
    as_caller(super_user)
    monkeypatch.setattr(k8s_clusters, "list_clusters", AsyncMock(side_effect=RuntimeError("the database went away")))

    line = await failed_call("list_clusters", {})

    assert line.startswith("admin-mcp call failed: ")
    assert "tool=list_clusters" in line
    assert "user=ADMIN001" in line
    assert "kind=unexpected" in line
    assert "error=RuntimeError" in line
    (record,) = _logged(caplog)
    assert record.exc_info and record.exc_info[0] is RuntimeError
    assert "the database went away" in caplog.text  # the traceback says what happened


def _database_error() -> DBAPIError:
    return DBAPIError(
        "INSERT INTO custom_serving_recipes (name, env) VALUES ($1, $2)",
        ("r1", '{"HF_TOKEN": "hf_secret_value"}'),
        ConnectionError("connection refused"),
    )


def _error_while_handling_a_database_error() -> RuntimeError:
    try:
        try:
            raise _database_error()
        except DBAPIError:
            raise RuntimeError("could not close the session")
    except RuntimeError as error:
        return error


@pytest.mark.parametrize(
    ("error", "kind"),
    [(_database_error(), "DBAPIError"), (_error_while_handling_a_database_error(), "RuntimeError")],
    ids=["raised by the query", "behind a later error"],
)
async def test_query_parameters_of_a_database_error_stay_out_of_the_log(
    failed_call, as_caller, super_user, monkeypatch, caplog, error, kind
):
    as_caller(super_user)
    monkeypatch.setattr(serving_recipes, "list_recipes", AsyncMock(side_effect=error))

    line = await failed_call("list_recipes", {})

    assert "kind=unexpected" in line
    assert f"error={kind}" in line
    assert "connection refused" in caplog.text
    assert "hf_secret_value" not in caplog.text


@pytest.mark.parametrize(
    ("name", "arguments"),
    [  # one tool of each group `register_tools` registers
        ("get_recipe_search_guide", {}),
        ("cancel_recipe_validation", {"job_id": ID}),
        ("whoami", {}),
        ("get_rollout_status", {"deployment_id": ID}),
        ("retry_aggregated_router", {"deployment_id": ID}),
    ],
)
async def test_a_failed_call_of_any_tool_is_logged_under_its_name(failed_call, as_caller, name, arguments):
    as_caller(error=ToolError("super user only"))

    assert f"tool={name} " in await failed_call(name, arguments)


async def test_a_call_that_succeeds_logs_nothing(registered, as_caller, super_user, caplog):
    as_caller(super_user)

    with _token_of("admin001"), caplog.at_level(logging.INFO):
        await registered.call_tool("whoami", {})

    assert _logged(caplog) == []


async def test_a_tool_keeps_its_parameters_and_description(registered):
    listed = {tool.name: tool for tool in await registered.list_tools()}

    diagnostics = listed["get_deployment_diagnostics"]
    assert set(diagnostics.input_schema["properties"]) == {"deployment_id", "role", "tail_lines"}
    assert diagnostics.input_schema["properties"]["tail_lines"]["maximum"] == 100
    assert diagnostics.description.startswith("Inspect events, pod conditions")
    assert "user id and global role" in listed["whoami"].description

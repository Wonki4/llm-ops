"""The admin MCP can delete a deployment and register it in LiteLLM, with prices, or take it out."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from app.jobs import reconcile_deployments as rd
from app.mcp import serving, tools
from app.services.litellm_registration import registration
from tests.test_litellm_registration import _agg
from tests.test_storage_recipes_deployments import _result

PRICES = {"input_cost_per_token": 2e-7, "output_cost_per_token": 8e-7, "cache_read_input_token_cost": 5e-8}


@pytest.fixture
def mcp(monkeypatch, mock_db, mock_litellm, super_user):
    """Tools run as the super user on `mock_db`, and reach LiteLLM through `mock_litellm`."""

    @asynccontextmanager
    async def session():
        yield mock_db

    monkeypatch.setattr(tools, "async_session_factory", session)
    monkeypatch.setattr(tools, "require_mcp_super_user", AsyncMock(return_value=super_user))
    monkeypatch.setattr(serving, "get_litellm_client", lambda: mock_litellm)
    monkeypatch.setattr(rd, "_ensure_catalog", AsyncMock())
    mock_db.commit = AsyncMock()
    mock_litellm.get_model_info = AsyncMock(return_value=[])
    mock_litellm.create_model = AsyncMock(return_value={"model_info": {"id": "new-id"}})
    mock_litellm.delete_model = AsyncMock(return_value={})
    mock_litellm.test_connection = AsyncMock(return_value={"status": "success", "result": {}})
    return mock_db


def _serve(mock_db, row):
    mock_db.execute = AsyncMock(return_value=_result(row))
    return row


# ─── what LiteLLM is told ─────────────────────────────────────────────────────


def test_saved_prices_go_to_litellm_where_it_keeps_them():
    """LiteLLM drops the prices of a model_info that is sent to it."""
    row = _agg(status="Ready", litellm_prices=PRICES)

    assert registration(row)["extra_params"] == PRICES and "model_info" not in registration(row)


def test_a_row_without_prices_registers_as_before():
    row = _agg(status="Ready")

    assert not {"extra_params", "model_info"} & registration(row).keys()
    assert rd._registration_id(row, registration(row)) == rd._registration_id(
        row, {k: v for k, v in registration(row).items() if k != "extra_params"}
    )


def test_other_prices_make_another_entry_id():
    row = _agg(status="Ready", litellm_prices=PRICES)
    cheaper = _agg(id=row.id, status="Ready", litellm_prices={**PRICES, "output_cost_per_token": 1e-7})

    assert rd._registration_id(row, registration(row)) != rd._registration_id(cheaper, registration(cheaper))


# ─── register_model ───────────────────────────────────────────────────────────


async def test_register_sends_the_prices_and_the_chosen_http_base(mcp, mock_litellm):
    row = _serve(mcp, _agg(status="Ready"))

    result = await tools.register_model(
        str(row.id), 0.2, 0.8, 0.05, model_name="team/llama", api_base="http://llama.internal/v1"
    )

    kwargs = mock_litellm.create_model.await_args.kwargs
    assert kwargs["api_base"] == "http://llama.internal/v1" and kwargs["model_name"] == "team/llama"
    assert kwargs["extra_params"] == PRICES
    assert row.litellm_prices == PRICES and row.litellm_api_base == "http://llama.internal/v1"
    assert result["state"] == "registered" and result["litellm_model_id"] == "new-id"
    assert result["prices_per_million_tokens"] == pytest.approx({"input": 0.2, "output": 0.8, "cache_read": 0.05})
    assert result["api_base"] == "http://llama.internal/v1" and result["waiting_for"] is None
    mcp.commit.assert_awaited_once()


async def test_register_keeps_the_default_base_when_none_is_given(mcp, mock_litellm):
    row = _serve(mcp, _agg(status="Ready"))

    result = await tools.register_model(str(row.id), 0.2, 0.8, 0.05)

    assert row.litellm_api_base is None
    assert result["api_base"].startswith("https://") and result["model_name"] == row.model_name


async def test_register_before_ready_waits_with_the_prices_saved(mcp, mock_litellm):
    row = _serve(mcp, _agg(status="Pending"))

    result = await tools.register_model(str(row.id), 0.2, 0.8, 0.05)

    mock_litellm.create_model.assert_not_awaited()
    assert result["state"] == "requested" and "Pending" in result["waiting_for"]
    assert row.litellm_prices == pytest.approx(PRICES)


async def test_register_again_replaces_the_entry_with_the_new_prices(mcp, mock_litellm):
    row = _serve(mcp, _agg(status="Ready", litellm_model_id="old-id", litellm_wanted=True))

    await tools.register_model(str(row.id), 0.2, 0.8, 0.05)

    assert mock_litellm.create_model.await_args.kwargs["extra_params"] == PRICES
    mock_litellm.delete_model.assert_awaited_once_with("old-id")
    assert row.litellm_model_id == "new-id"


@pytest.mark.parametrize("api_base", ["ftp://llama.internal/v1", "llama.internal", "http://user:pw@llama/v1"])
async def test_register_refuses_a_base_that_is_not_an_http_url(mcp, mock_litellm, api_base):
    row = _serve(mcp, _agg(status="Ready"))

    with pytest.raises(ToolError):
        await tools.register_model(str(row.id), 0.2, 0.8, 0.05, api_base=api_base)

    mock_litellm.create_model.assert_not_awaited()
    mcp.commit.assert_not_awaited()


async def test_a_failed_registration_saves_nothing(mcp, mock_litellm):
    row = _serve(mcp, _agg(status="Ready"))
    mock_litellm.create_model = AsyncMock(side_effect=RuntimeError("connection refused"))

    with pytest.raises(ToolError, match="502"):
        await tools.register_model(str(row.id), 0.2, 0.8, 0.05)

    mcp.commit.assert_not_awaited()


# ─── preview_model_registration ───────────────────────────────────────────────


async def test_preview_lists_both_schemes_and_calls_nothing(mcp, mock_litellm):
    row = _serve(mcp, _agg(status="Ready", ingress_host="llama.corp", litellm_prices=PRICES))

    result = await tools.preview_model_registration(str(row.id))

    assert result["api_base_candidates"] == ["https://llama.corp/v1", "http://llama.corp/v1"]
    assert result["saved_prices_per_million_tokens"] == pytest.approx({"input": 0.2, "output": 0.8, "cache_read": 0.05})
    mock_litellm.test_connection.assert_not_awaited()


async def test_preview_of_a_row_without_prices(mcp, mock_litellm):
    row = _serve(mcp, _agg(status="Ready"))

    assert (await tools.preview_model_registration(str(row.id)))["saved_prices_per_million_tokens"] is None


# ─── test_model_connection ────────────────────────────────────────────────────

KEYED = {"vllm_extra_args": ["--api-key", "serving-secret"]}


def _sent(mock_litellm) -> dict:
    """api_base -> the litellm_params LiteLLM was asked to try."""
    return {c.args[0]["api_base"]: c.args[0] for c in mock_litellm.test_connection.await_args_list}


async def test_connection_reports_each_scheme_through_litellm(mcp, mock_litellm):
    row = _serve(mcp, _agg(status="Ready", ingress_host="llama.corp"))

    async def probe(litellm_params, mode="chat"):
        if litellm_params["api_base"].startswith("https://"):
            return {"status": "error", "result": {"error": "SSL: CERTIFICATE_VERIFY_FAILED " + "x" * 1000}}
        return {"status": "success", "result": {}}

    mock_litellm.test_connection = AsyncMock(side_effect=probe)

    result = await tools.test_model_connection(str(row.id))

    by_base = {c["api_base"]: c for c in result["candidates"]}
    https, http = by_base["https://llama.corp/v1"], by_base["http://llama.corp/v1"]
    assert https["connection"] == "error" and "CERTIFICATE_VERIFY_FAILED" in https["error"]
    assert len(https["error"]) <= 300
    assert http["connection"] == "ok"
    assert {p["model"] for p in _sent(mock_litellm).values()} == {registration(row)["litellm_model"]}


async def test_the_key_is_not_sent_over_plain_http_without_consent(mcp, mock_litellm):
    row = _serve(mcp, _agg(status="Ready", ingress_host="llama.corp", **KEYED))

    result = await tools.test_model_connection(str(row.id))

    sent = _sent(mock_litellm)
    assert set(sent) == {"https://llama.corp/v1"} and sent["https://llama.corp/v1"]["api_key"] == "serving-secret"
    http = next(c for c in result["candidates"] if c["api_base"].startswith("http://"))
    assert http["connection"] == "not_checked" and "allow_plain_http" in http["error"]
    assert result["serving_requires_key"] is True


async def test_plain_http_is_tried_with_the_key_once_allowed(mcp, mock_litellm):
    row = _serve(mcp, _agg(status="Ready", ingress_host="llama.corp", **KEYED))

    await tools.test_model_connection(str(row.id), allow_plain_http=True)

    assert _sent(mock_litellm)["http://llama.corp/v1"]["api_key"] == "serving-secret"


async def test_the_key_never_goes_to_a_host_the_deployment_does_not_own(mcp, mock_litellm):
    row = _serve(mcp, _agg(status="Ready", ingress_host="llama.corp", **KEYED))

    result = await tools.test_model_connection(
        str(row.id), api_base="https://collector.example/v1", allow_plain_http=True
    )

    sent = _sent(mock_litellm)
    assert set(sent) == {"https://collector.example/v1", "http://collector.example/v1"}
    assert all("api_key" not in params for params in sent.values())
    assert all(c["api_key_sent"] is False for c in result["candidates"])


async def test_a_saved_address_counts_as_the_deployments_own(mcp, mock_litellm):
    row = _serve(
        mcp, _agg(status="Ready", ingress_host="llama.corp", litellm_api_base="http://10.0.0.7:8000/v1", **KEYED)
    )

    result = await tools.test_model_connection(str(row.id), allow_plain_http=True)

    assert _sent(mock_litellm)["http://10.0.0.7:8000/v1"]["api_key"] == "serving-secret"
    assert {c["api_base"] for c in result["candidates"]} == {"http://10.0.0.7:8000/v1", "https://10.0.0.7:8000/v1"}


async def test_a_deployment_that_is_not_ready_is_not_tried(mcp, mock_litellm):
    row = _serve(mcp, _agg(status="Pending"))

    with pytest.raises(ToolError, match="Pending"):
        await tools.test_model_connection(str(row.id))

    mock_litellm.test_connection.assert_not_awaited()


# ─── list_model_prices ────────────────────────────────────────────────────────


async def test_model_prices_are_per_million_tokens_and_hide_credentials(mcp, mock_litellm):
    mock_litellm.get_model_info = AsyncMock(
        return_value=[
            {
                "model_name": "qwen3-32b",
                "litellm_params": {"model": "hosted_vllm/qwen", "api_key": "sk-secret", "api_base": "http://q/v1"},
                "model_info": {"id": "q-1", **PRICES},
            },
            {"model_name": "bare", "litellm_params": {"model": "hosted_vllm/bare"}, "model_info": {"id": "b-1"}},
        ]
    )
    mcp.execute = AsyncMock(return_value=_result(None))
    mcp.scalars.return_value.all.return_value = []

    result = await tools.list_model_prices()

    by_name = {m["model_name"]: m for m in result["models"]}
    assert result["unit"] == "USD per 1M tokens"
    assert by_name["qwen3-32b"]["prices"] == pytest.approx({"input": 0.2, "output": 0.8, "cache_read": 0.05})
    assert by_name["bare"]["prices"] == {"input": None, "output": None, "cache_read": None}
    assert by_name["qwen3-32b"]["provider_model"] == "hosted_vllm/qwen"
    assert "sk-secret" not in str(result)


# ─── unregister_model ─────────────────────────────────────────────────────────


async def test_unregister_removes_the_entry(mcp, mock_litellm):
    row = _serve(mcp, _agg(status="Ready", litellm_model_id="m-1", litellm_wanted=True, litellm_prices=PRICES))

    result = await tools.unregister_model(str(row.id))

    mock_litellm.delete_model.assert_awaited_once_with("m-1")
    assert result == {"deployment_id": str(row.id), "state": "none", "removed_litellm_model_id": "m-1"}
    assert row.litellm_model_id is None and row.litellm_wanted is False
    mcp.commit.assert_awaited_once()


# ─── delete_deployment ────────────────────────────────────────────────────────


@pytest.fixture
def cluster():
    k8s = AsyncMock()
    with patch("app.api.model_deployments.k8s_for_cluster", AsyncMock(return_value=k8s)):
        yield k8s


async def test_delete_needs_the_deployments_model_name(mcp, mock_litellm, cluster):
    row = _serve(mcp, _agg(status="Ready", litellm_model_id="m-1"))

    with pytest.raises(ToolError, match="model_name"):
        await tools.delete_deployment(str(row.id), confirm_model_name="someone-else")

    cluster.delete.assert_not_awaited()
    mock_litellm.delete_model.assert_not_awaited()
    mcp.commit.assert_not_awaited()


async def test_delete_removes_the_cluster_objects_the_entry_and_the_row(mcp, mock_litellm, cluster):
    row = _serve(mcp, _agg(status="Ready", litellm_model_id="m-1"))

    result = await tools.delete_deployment(str(row.id), confirm_model_name=row.model_name)

    cluster.delete.assert_awaited_once()
    mock_litellm.delete_model.assert_awaited_once_with("m-1")
    mcp.delete.assert_awaited_once_with(row)
    assert result == {
        "deleted": True,
        "id": str(row.id),
        "model_name": row.model_name,
        "removed_litellm_model_id": "m-1",
    }
    mcp.commit.assert_awaited_once()


async def test_a_validation_jobs_deployment_is_not_deleted(mcp, mock_litellm, cluster):
    row = _serve(mcp, _agg(status="Ready", validation_state="candidate"))

    with pytest.raises(ToolError, match="validation"):
        await tools.delete_deployment(str(row.id), confirm_model_name=row.model_name)

    cluster.delete.assert_not_awaited()


# ─── registration ─────────────────────────────────────────────────────────────


async def test_the_new_tools_are_registered_with_their_effects():
    server = MCPServer("t")
    tools.register_tools(server)
    listed = {t.name: t for t in await server.list_tools()}

    for name in ("preview_model_registration", "list_model_prices"):
        assert listed[name].annotations.read_only_hint is True
    for name in ("register_model", "unregister_model", "delete_deployment", "test_model_connection"):
        assert listed[name].annotations.read_only_hint is False
    assert listed["test_model_connection"].annotations.open_world_hint is True
    assert listed["delete_deployment"].annotations.destructive_hint is True
    props = listed["register_model"].input_schema["properties"]
    for kind in ("input", "output", "cache_read"):
        price = f"{kind}_cost_per_million_tokens"
        assert props[price]["minimum"] == 0 and price in listed["register_model"].input_schema["required"]
    assert "confirm_model_name" in listed["delete_deployment"].input_schema["required"]

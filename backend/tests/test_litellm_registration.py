"""LiteLLM registration: the public name is configurable (and shareable); the served name is what vLLM answers to."""

import uuid
from unittest.mock import AsyncMock, patch

import pytest

from app.services.litellm_registration import litellm_name, registration, served_model_name
from tests.test_storage_recipes_deployments import DEPLOY, _dep_row, _k8s, _phases, _refresh, _resolved, _result


def _agg(**kw):
    return _dep_row(**{"storages": [], **kw})


@pytest.mark.parametrize(
    ("kw", "served"),
    [
        ({}, "/models/llama"),  # vLLM's default served name is the whole --model value
        ({"engine_args": {"served-model-name": "llama-3"}}, "llama-3"),
        ({"vllm_extra_args": ["--served-model-name=llama-x"]}, "llama-x"),
        ({"vllm_extra_args": ["--served-model-name", "a", "b"]}, "a"),
        ({"engine": "sglang"}, "/models/llama"),
        ({"engine": "sglang", "engine_args": {"served-model-name": "sg"}}, "sg"),
    ],
)
def test_served_model_name(kw, served):
    assert served_model_name(_agg(**kw)) == served


def test_pd_served_name_is_the_decode_pools():
    dep = _agg(
        serving_mode="pd",
        pd_config={
            "prefill": {"replicas": 1, "engine_args": {"served-model-name": "p"}},
            "decode": {"replicas": 1, "pd_extras": {
                "args": ["--port=8200", '--kv-transfer-config={"kv_connector":"NixlConnector","kv_role":"kv_consumer"}',
                         "--served-model-name=d"],
                "env": {"VLLM_NIXL_SIDE_CHANNEL_HOST": "fieldRef:status.podIP"},
                "labels": {"llm-d.ai/role": "decode"},
            }},
        },
    )
    assert served_model_name(dep) == "d"


def test_litellm_name_defaults_to_model_name():
    assert litellm_name(_agg()) == "llama"
    assert litellm_name(_agg(litellm_model_name="meta/Llama-3")) == "meta/Llama-3"


@pytest.mark.parametrize(
    "kw",
    [
        {"vllm_extra_args": ["--api-key", "secret"]},
        {"engine_args": {"api-key": "secret"}},
        {"env": {"VLLM_API_KEY": "secret"}},
    ],
)
def test_the_registered_key_is_the_one_the_serving_asks_for(kw):
    assert registration(_agg(ingress_host="llama.local", **kw))["api_key"] == "secret"


def test_registration_arguments():
    reg = registration(_agg(litellm_model_name="meta/Llama-3", ingress_host="llama.local", ingress_path="/v1x/"))
    assert reg == {
        "model_name": "meta/Llama-3",
        "litellm_model": "hosted_vllm//models/llama",
        "api_base": "https://llama.local/v1x/v1",
        "api_key": "EMPTY",
    }


# ─── API ─────────────────────────────────────────────────────


def _patches(k8s):
    return (
        patch("app.api.model_deployments.k8s_for_cluster", AsyncMock(return_value=k8s)),
        patch("app.api.model_deployments.resolve_entries", AsyncMock(side_effect=_resolved)),
        _phases({"models-pvc": "Bound"}),
    )


async def test_create_stores_litellm_name_blank_means_default(client_for_user, super_user, mock_db, llmd_router_env):
    mock_db.execute = AsyncMock(return_value=_result(None))
    mock_db.refresh = AsyncMock(side_effect=_refresh)
    a, b, c = _patches(_k8s())
    with a, b, c:
        async with client_for_user(super_user) as client:
            named = await client.post("/api/model-deployments", json={**DEPLOY, "litellm_model_name": " meta/Llama-3 "})
            blank = await client.post("/api/model-deployments", json={**DEPLOY, "litellm_model_name": "  "})
    assert named.status_code == 201, named.text
    assert named.json()["litellm_model_name"] == "meta/Llama-3"
    assert blank.json()["litellm_model_name"] is None


@pytest.mark.usefixtures("no_llmd_conversion")
async def test_rename_drops_the_old_litellm_entry(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(litellm_model_id="old-id", status="Ready")
    mock_db.execute = AsyncMock(return_value=_result(row))
    mock_db.refresh = AsyncMock(side_effect=_refresh)
    mock_litellm.delete_model = AsyncMock(return_value={})
    a, b, c = _patches(_k8s())
    with a, b, c:
        async with client_for_user(super_user) as client:
            resp = await client.put(f"/api/model-deployments/{row.id}", json={"litellm_model_name": "meta/Llama-3"})
    assert resp.status_code == 200, resp.text
    mock_litellm.delete_model.assert_awaited_once_with("old-id")
    data = resp.json()
    # the reconciler registers the new name on the Updating → Ready transition
    assert data["litellm_model_id"] is None and data["status"] == "Updating"


@pytest.mark.usefixtures("no_llmd_conversion")
async def test_an_edit_that_drops_the_entry_asks_for_it_again(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(litellm_model_id="old-id", status="Ready")  # no flag: registered by an old worker
    mock_db.execute = AsyncMock(return_value=_result(row))
    mock_db.refresh = AsyncMock(side_effect=_refresh)
    mock_litellm.delete_model = AsyncMock(return_value={})
    a, b, c = _patches(_k8s())
    with a, b, c:
        async with client_for_user(super_user) as client:
            resp = await client.put(f"/api/model-deployments/{row.id}", json={"litellm_model_name": "meta/Llama-3"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["registration_state"] == "requested" and row.litellm_wanted is True


@pytest.mark.usefixtures("no_llmd_conversion")
async def test_served_name_change_also_re_registers(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(litellm_model_id="old-id")
    mock_db.execute = AsyncMock(return_value=_result(row))
    mock_db.refresh = AsyncMock(side_effect=_refresh)
    mock_litellm.delete_model = AsyncMock(return_value={})
    a, b, c = _patches(_k8s())
    with a, b, c:
        async with client_for_user(super_user) as client:
            resp = await client.put(
                f"/api/model-deployments/{row.id}", json={"engine_args": {"served-model-name": "x"}}
            )
    assert resp.status_code == 200, resp.text
    mock_litellm.delete_model.assert_awaited_once_with("old-id")


@pytest.mark.usefixtures("no_llmd_conversion")
async def test_update_that_keeps_the_registration_keeps_the_entry(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(litellm_model_id="old-id", litellm_model_name="meta/Llama-3")
    mock_db.execute = AsyncMock(return_value=_result(row))
    mock_db.refresh = AsyncMock(side_effect=_refresh)
    mock_litellm.delete_model = AsyncMock(return_value={})
    a, b, c = _patches(_k8s())
    with a, b, c:
        async with client_for_user(super_user) as client:
            resp = await client.put(
                f"/api/model-deployments/{row.id}", json={"replicas": 3, "litellm_model_name": "meta/Llama-3"}
            )
    assert resp.status_code == 200, resp.text
    mock_litellm.delete_model.assert_not_awaited()
    assert resp.json()["litellm_model_id"] == "old-id"


@pytest.mark.usefixtures("no_llmd_conversion")
async def test_failed_apply_keeps_the_litellm_entry(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(litellm_model_id="old-id")
    mock_db.execute = AsyncMock(return_value=_result(row))
    mock_db.refresh = AsyncMock(side_effect=_refresh)
    mock_litellm.delete_model = AsyncMock(return_value={})
    k8s = _k8s()
    k8s.create_or_patch = AsyncMock(side_effect=RuntimeError("apiserver down"))
    a, b, c = _patches(k8s)
    with a, b, c:
        async with client_for_user(super_user) as client:
            resp = await client.put(f"/api/model-deployments/{row.id}", json={"litellm_model_name": "new"})
    assert resp.status_code == 502
    mock_litellm.delete_model.assert_not_awaited()


async def test_reregister_requires_ready(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(status="Pending", litellm_model_id="old-id", litellm_model_name="a")
    mock_db.execute = AsyncMock(return_value=_result(row))
    mock_litellm.create_model = AsyncMock()
    async with client_for_user(super_user) as client:
        resp = await client.post(
            f"/api/model-deployments/{row.id}/litellm-registration", json={"litellm_model_name": "b"}
        )
    assert resp.status_code == 409
    mock_litellm.create_model.assert_not_awaited()
    assert row.litellm_model_name == "a"


async def test_reregister_creates_new_then_drops_old(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(status="Ready", litellm_model_id="old-id", litellm_model_name="meta/Llama-3")
    mock_db.execute = AsyncMock(side_effect=[_result(row), _result(None)])  # row, then catalog lookup
    order = []
    created = {"model_info": {"id": "new-id"}}
    mock_litellm.create_model = AsyncMock(side_effect=lambda **kw: order.append("create") or created)
    mock_litellm.delete_model = AsyncMock(side_effect=lambda mid: order.append(f"delete:{mid}") or {})
    async with client_for_user(super_user) as client:
        resp = await client.post(f"/api/model-deployments/{row.id}/litellm-registration")
    assert resp.status_code == 200, resp.text
    assert order == ["create", "delete:old-id"]
    assert resp.json()["litellm_model_id"] == "new-id"
    kwargs = mock_litellm.create_model.await_args.kwargs
    assert kwargs["model_name"] == "meta/Llama-3" and kwargs["litellm_model"] == "hosted_vllm//models/llama"
    from app.db.models.custom_model_catalog import CustomModelCatalog

    assert [c.args[0].model_name for c in mock_db.add.call_args_list if isinstance(c.args[0], CustomModelCatalog)] == [
        "meta/Llama-3"
    ]


async def test_reregister_failure_keeps_the_old_entry(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(status="Ready", litellm_model_id="old-id")
    mock_db.execute = AsyncMock(return_value=_result(row))
    mock_litellm.create_model = AsyncMock(side_effect=RuntimeError("litellm down"))
    mock_litellm.delete_model = AsyncMock()
    async with client_for_user(super_user) as client:
        resp = await client.post(f"/api/model-deployments/{row.id}/litellm-registration")
    assert resp.status_code == 502
    mock_litellm.delete_model.assert_not_awaited()
    assert row.litellm_model_id == "old-id"


async def test_request_for_a_pd_deployment_waits_for_the_router(client_for_user, super_user, mock_db, mock_litellm):
    row = _dep_row(status="Ready", serving_mode="pd", pd_config={"prefill": {"replicas": 1}, "decode": {"replicas": 1}},
                   router_stack_id=uuid.uuid4())
    mock_db.execute = AsyncMock(return_value=_result(row))
    mock_litellm.create_model = AsyncMock()
    target = AsyncMock(return_value=(None, "router 'x' is OutOfSync/Progressing"))
    with patch("app.jobs.reconcile_deployments._router_target", target):
        async with client_for_user(super_user) as client:
            resp = await client.post(f"/api/model-deployments/{row.id}/litellm-registration")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["registration_state"] == "requested" and "OutOfSync" in body["registration_reason"]
    assert row.litellm_wanted is True
    mock_litellm.create_model.assert_not_awaited()


def test_litellm_names_may_be_shared():
    """Two deployments, one LiteLLM name: nothing rejects it (LiteLLM load-balances them)."""
    from app.db.models.custom_model_deployment import CustomModelDeployment

    col = CustomModelDeployment.__table__.c.litellm_model_name
    assert not col.unique and col.nullable


@pytest.mark.usefixtures("no_llmd_conversion")
async def test_unrenderable_previous_state_leaves_litellm_alone(client_for_user, super_user, mock_db, mock_litellm):
    """A row whose old state can't be rendered gives no baseline: keep the entry rather than guess."""
    row = _dep_row(litellm_model_id="old-id")  # storage snapshot without a type: does not render
    mock_db.execute = AsyncMock(return_value=_result(row))
    mock_db.refresh = AsyncMock(side_effect=_refresh)
    mock_litellm.delete_model = AsyncMock(return_value={})
    a, b, c = _patches(_k8s())
    with a, b, c:
        async with client_for_user(super_user) as client:
            resp = await client.put(f"/api/model-deployments/{row.id}", json={"replicas": 2})
    assert resp.status_code == 200, resp.text
    mock_litellm.delete_model.assert_not_awaited()


async def test_detail_shows_what_litellm_sends(client_for_user, super_user, mock_db):
    row = _agg(litellm_model_name="meta/Llama-3")
    stacks = AsyncMock()
    stacks.scalars = lambda: type("S", (), {"all": lambda self: []})()
    mock_db.execute = AsyncMock(side_effect=[_result(row), stacks, _result(None)])
    with patch("app.api.model_deployments._recipe_names", AsyncMock(return_value={})):
        async with client_for_user(super_user) as client:
            resp = await client.get(f"/api/model-deployments/{row.id}")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["litellm_model_name"] == "meta/Llama-3"
    assert data["litellm_model"] == "hosted_vllm//models/llama"


@pytest.mark.parametrize(
    ("path", "override", "expected"),
    [
        ("/", None, "https://llama.local/v1"),
        ("/edge/v1/", None, "https://llama.local/edge/v1"),
        ("/edge", None, "https://llama.local/edge/v1"),
        ("/", "http://api.api.com:8181/v1", "http://api.api.com:8181/v1"),
        ("/", "https://gateway.example/custom", "https://gateway.example/custom"),
    ],
)
async def test_preview_matches_persisted_registration(
    client_for_user, super_user, mock_db, llmd_router_env, path, override, expected
):
    body = {
        **DEPLOY,
        "ingress_path": path,
        "litellm_api_base": override,
        "env": {"VLLM_API_KEY": "secret"},
        "engine_args": {"served-model-name": "upstream"},
        "litellm_model_name": "public",
    }
    mock_db.execute = AsyncMock(return_value=_result(None))
    mock_db.refresh = AsyncMock(side_effect=_refresh)
    a, b, c = _patches(_k8s())
    with a, b, c:
        async with client_for_user(super_user) as client:
            preview = await client.post("/api/model-deployments/registration-preview", json=body)
            assert preview.status_code == 200, preview.text
            mock_db.add.assert_not_called()
            created = await client.post("/api/model-deployments", json=body)
    assert created.status_code == 201, created.text
    previewed = {k: v for k, v in preview.json().items() if k not in ("ingress", "routing")}
    assert previewed == {"model_name": "public", "litellm_model": "hosted_vllm/upstream", "api_base": expected}
    assert preview.json()["routing"]["mode"] == "llm-d"  # every aggregated deployment has its own router
    dep = mock_db.add.call_args_list[0].args[0]  # the deployment; its router stack is added after it
    assert registration(dep) == {**previewed, "api_key": "secret"}


async def test_pd_preview_uses_linked_router_and_decode(client_for_user, super_user, mock_db, llmd_router_env):
    from types import SimpleNamespace

    mock_db.execute = AsyncMock(return_value=_result(SimpleNamespace(ingress_host="linked.example")))
    body = {
        **DEPLOY,
        "serving_mode": "pd",
        "pd_config": {
            "prefill": {"engine_args": {"served-model-name": "p"}},
            "decode": {"engine_args": {"served-model-name": "d"}},
        },
    }
    async with client_for_user(super_user) as client:
        response = await client.post("/api/model-deployments/registration-preview", json=body)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "model_name": "llama",
        "litellm_model": "hosted_vllm/d",
        "api_base": "https://linked.example/v1",
    }


@pytest.mark.parametrize("bad_url", ["api.api.com/v1", "ftp://api.api.com/v1", "https://example.com/v1?token=x"])
async def test_registration_rejects_invalid_override(client_for_user, super_user, bad_url):
    async with client_for_user(super_user) as client:
        for path in ("/api/model-deployments/registration-preview", "/api/model-deployments"):
            assert (await client.post(path, json={**DEPLOY, "litellm_api_base": bad_url})).status_code == 422

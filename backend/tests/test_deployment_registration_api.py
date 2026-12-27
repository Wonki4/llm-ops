"""Asking for, making and removing a portal deployment's LiteLLM registration."""

import uuid
from unittest.mock import AsyncMock, patch

from app.jobs import reconcile_deployments as rd
from app.services.litellm_registration import registration
from tests.test_litellm_registration import _agg
from tests.test_storage_recipes_deployments import _result

URL = "/api/model-deployments/{}/litellm-registration"


def _ready(**kw):
    return _agg(status="Ready", **kw)


def _events(mock_db):
    return [c.args[0].event_type for c in mock_db.add.call_args_list if getattr(c.args[0], "event_type", None)]


def _serve(mock_db, mock_litellm, row, *, created="new-id", listed=()):
    mock_db.execute = AsyncMock(return_value=_result(row))
    mock_litellm.get_model_info = AsyncMock(return_value=list(listed))
    mock_litellm.create_model = AsyncMock(return_value={"model_info": {"id": created}})
    mock_litellm.delete_model = AsyncMock(return_value={})


async def test_register_a_ready_deployment_under_an_edited_name(client_for_user, super_user, mock_db, mock_litellm):
    row = _ready()
    _serve(mock_db, mock_litellm, row)
    async with client_for_user(super_user) as client:
        resp = await client.post(URL.format(row.id), json={"litellm_model_name": "meta/Llama-3"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["registration_state"], body["registration_reason"]) == ("registered", None)
    assert (body["litellm_model_id"], body["litellm_model_name"]) == ("new-id", "meta/Llama-3")
    assert row.litellm_wanted is True and _events(mock_db) == ["LitellmRegistered"]
    kwargs = mock_litellm.create_model.await_args.kwargs
    assert kwargs["model_name"] == "meta/Llama-3" and kwargs["model_id"] == rd._registration_id(row, registration(row))


async def test_pressing_register_again_adopts_the_entry_made(
    client_for_user, super_user, mock_db, mock_litellm, stored_entry
):
    row = _ready()
    made = rd._registration_id(row, registration(row))
    _serve(mock_db, mock_litellm, row)
    stored_entry.side_effect = lambda model_id: {"model_info": {"id": made}} if model_id == made else None
    async with client_for_user(super_user) as client:
        resp = await client.post(URL.format(row.id))
    assert resp.json()["litellm_model_id"] == made
    mock_litellm.create_model.assert_not_awaited()


async def test_register_before_ready_records_the_request(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(status="Pending")
    _serve(mock_db, mock_litellm, row)
    async with client_for_user(super_user) as client:
        resp = await client.post(URL.format(row.id), json={"litellm_model_name": "team/llama"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["registration_state"] == "requested"
    assert resp.json()["registration_reason"] == "Deployment is Pending; only a Ready deployment can be registered"
    assert (row.litellm_wanted, row.litellm_model_name, row.litellm_model_id) == (True, "team/llama", None)
    mock_litellm.create_model.assert_not_awaited()
    assert _events(mock_db) == []


async def test_no_body_keeps_the_name_and_a_blank_name_goes_back_to_the_deployments(
    client_for_user, super_user, mock_db, mock_litellm
):
    row = _ready(litellm_model_name="kept")
    _serve(mock_db, mock_litellm, row)
    async with client_for_user(super_user) as client:
        await client.post(URL.format(row.id))
        assert mock_litellm.create_model.await_args.kwargs["model_name"] == "kept"
        row.litellm_model_id = None
        await client.post(URL.format(row.id), json={"litellm_model_name": "  "})
    assert mock_litellm.create_model.await_args.kwargs["model_name"] == "llama" and row.litellm_model_name is None


async def test_a_litellm_failure_changes_nothing(client_for_user, super_user, mock_db, mock_litellm):
    row = _ready(litellm_model_name="before")
    _serve(mock_db, mock_litellm, row)
    mock_litellm.create_model = AsyncMock(side_effect=RuntimeError("down"))
    async with client_for_user(super_user) as client:
        resp = await client.post(URL.format(row.id), json={"litellm_model_name": "after"})
    assert resp.status_code == 502
    assert (row.litellm_model_name, row.litellm_model_id, bool(row.litellm_wanted)) == ("before", None, False)


async def test_reregistering_marks_the_request(client_for_user, super_user, mock_db, mock_litellm):
    row = _ready(litellm_model_id="old-id")  # an entry made by an old worker: no flag
    _serve(mock_db, mock_litellm, row)
    async with client_for_user(super_user) as client:
        resp = await client.post(URL.format(row.id))
    assert resp.json()["litellm_model_id"] == "new-id" and row.litellm_wanted is True
    assert "model_id" not in mock_litellm.create_model.await_args.kwargs  # a fresh id, never the old one again


async def test_reregistering_takes_the_new_entry_back_when_the_old_one_stays(
    client_for_user, super_user, mock_db, mock_litellm
):
    row = _ready(litellm_model_id="old-id", litellm_model_name="before")
    _serve(mock_db, mock_litellm, row, listed=[{"model_info": {"id": "old-id"}}])
    deleted = []

    async def delete(model_id):
        deleted.append(model_id)
        if model_id == "old-id":
            raise RuntimeError("500")
        return {}

    mock_litellm.delete_model = AsyncMock(side_effect=delete)
    async with client_for_user(super_user) as client:
        resp = await client.post(URL.format(row.id), json={"litellm_model_name": "after"})
    assert resp.status_code == 502 and deleted == ["old-id", "new-id"]
    assert (row.litellm_model_id, row.litellm_model_name) == ("old-id", "before")


async def test_validation_attempts_are_refused(client_for_user, super_user, mock_db, mock_litellm):
    row = _ready(validation_state="candidate")
    _serve(mock_db, mock_litellm, row)
    async with client_for_user(super_user) as client:
        codes = [(await client.request(m, URL.format(row.id))).status_code for m in ("GET", "POST", "DELETE")]
    assert codes == [409, 409, 409]


async def test_unregister_works_for_a_missing_deployment(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(status="Missing", litellm_model_id="m-1", litellm_wanted=True)
    _serve(mock_db, mock_litellm, row)
    async with client_for_user(super_user) as client:
        resp = await client.delete(URL.format(row.id))
    assert resp.status_code == 200 and resp.json()["registration_state"] == "none"
    assert (row.litellm_model_id, row.litellm_wanted) == (None, False)
    mock_litellm.delete_model.assert_awaited_once_with("m-1")
    assert _events(mock_db) == ["LitellmUnregistered"]


async def test_unregister_accepts_an_entry_litellm_no_longer_has(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(status="Missing", litellm_model_id="stale", litellm_wanted=True)
    _serve(mock_db, mock_litellm, row)
    mock_litellm.delete_model = AsyncMock(side_effect=RuntimeError("400 not found in db"))
    async with client_for_user(super_user) as client:
        resp = await client.delete(URL.format(row.id))
    assert resp.status_code == 200 and row.litellm_model_id is None


async def test_unregister_failure_changes_nothing(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(litellm_model_id="m-1", litellm_wanted=True)
    _serve(mock_db, mock_litellm, row, listed=[{"model_info": {"id": "m-1"}}])
    mock_litellm.delete_model = AsyncMock(side_effect=RuntimeError("down"))
    async with client_for_user(super_user) as client:
        resp = await client.delete(URL.format(row.id))
    assert resp.status_code == 502
    assert (row.litellm_model_id, row.litellm_wanted) == ("m-1", True) and _events(mock_db) == []


async def test_cancelling_a_request_and_unregistering_nothing(client_for_user, super_user, mock_db, mock_litellm):
    asked, plain = _agg(status="Pending", litellm_wanted=True), _agg()
    async with client_for_user(super_user) as client:
        _serve(mock_db, mock_litellm, asked)
        assert (await client.delete(URL.format(asked.id))).json()["registration_state"] == "none"
        assert asked.litellm_wanted is False and _events(mock_db) == ["LitellmUnregistered"]
        _serve(mock_db, mock_litellm, plain)
        assert (await client.delete(URL.format(plain.id))).status_code == 200
    assert _events(mock_db) == ["LitellmUnregistered"]  # nothing to undo, nothing recorded
    mock_litellm.delete_model.assert_not_awaited()


async def test_status_suggests_the_name_and_counts_shared_names(client_for_user, super_user, mock_db, mock_litellm):
    row = _ready(litellm_model_id="own")
    names = [("shared", "a"), ("shared", "own"), ("other", "b")]
    _serve(mock_db, mock_litellm, row, listed=[{"model_name": n, "model_info": {"id": i}} for n, i in names])
    async with client_for_user(super_user) as client:
        resp = await client.get(URL.format(row.id), params={"name": " shared "})
    assert resp.json() == {
        "state": "registered", "suggested_name": "llama", "model_name": "shared",
        "litellm_model": "hosted_vllm//models/llama", "api_base": "https://h/v1",
        "ready": True, "reason": None, "same_name_connections": 1,
        "saved_prices_per_million_tokens": None, "saved_access_groups": [],
    }


async def test_status_of_a_routed_deployment_whose_router_is_not_ready(
    client_for_user, super_user, mock_db, mock_litellm
):
    row = _ready(serving_mode="pd", pd_config={"prefill": {"replicas": 1}, "decode": {"replicas": 1}},
                 router_stack_id=uuid.uuid4())
    _serve(mock_db, mock_litellm, row)
    mock_litellm.get_model_info = AsyncMock(side_effect=RuntimeError("down"))
    target = AsyncMock(return_value=(None, "router 'x' is OutOfSync/Progressing"))
    with patch("app.jobs.reconcile_deployments._router_target", target):
        async with client_for_user(super_user) as client:
            body = (await client.get(URL.format(row.id))).json()
    assert (body["state"], body["api_base"], body["ready"]) == ("none", None, False)
    assert body["reason"] == "Router not ready: router 'x' is OutOfSync/Progressing"
    assert body["same_name_connections"] is None

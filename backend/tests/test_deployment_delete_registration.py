"""Deleting a deployment takes its LiteLLM entry with it, on the admin path too."""

from unittest.mock import AsyncMock, MagicMock, patch

from tests.test_litellm_registration import _agg
from tests.test_storage_recipes_deployments import _result


async def _delete(client_for_user, super_user, mock_db, row, k8s):
    mock_db.execute = AsyncMock(return_value=_result(row))
    with patch("app.api.model_deployments.k8s_for_cluster", AsyncMock(return_value=k8s)):
        async with client_for_user(super_user) as client:
            return await client.delete(f"/api/model-deployments/{row.id}")


def _k8s(error=None):
    k8s = MagicMock()
    k8s.delete = AsyncMock(side_effect=error)
    return k8s


async def test_admin_delete_removes_the_litellm_entry(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(litellm_model_id="m-1")
    mock_litellm.delete_model = AsyncMock(return_value={})
    resp = await _delete(client_for_user, super_user, mock_db, row, _k8s())
    assert resp.status_code == 200, resp.text
    mock_litellm.delete_model.assert_awaited_once_with("m-1")
    mock_db.delete.assert_awaited_once_with(row)


async def test_admin_delete_still_removes_the_row_when_the_cluster_cannot_be_reached(
    client_for_user, super_user, mock_db, mock_litellm
):
    row = _agg(litellm_model_id="m-1")
    mock_litellm.delete_model = AsyncMock(return_value={})
    resp = await _delete(client_for_user, super_user, mock_db, row, _k8s(RuntimeError("unreachable")))
    assert resp.status_code == 200, resp.text
    mock_db.delete.assert_awaited_once_with(row)
    mock_litellm.delete_model.assert_awaited_once_with("m-1")


async def test_admin_delete_fails_when_the_entry_cannot_be_removed(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(litellm_model_id="m-1")
    mock_litellm.delete_model = AsyncMock(side_effect=RuntimeError("down"))
    mock_litellm.get_model_info = AsyncMock(return_value=[{"model_info": {"id": "m-1"}}])
    resp = await _delete(client_for_user, super_user, mock_db, row, _k8s())
    assert resp.status_code == 502


async def test_admin_delete_of_an_unregistered_deployment_does_not_call_litellm(
    client_for_user, super_user, mock_db, mock_litellm
):
    mock_litellm.delete_model = AsyncMock()
    resp = await _delete(client_for_user, super_user, mock_db, _agg(), _k8s())
    assert resp.status_code == 200
    mock_litellm.delete_model.assert_not_awaited()

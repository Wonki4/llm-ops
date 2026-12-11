"""Reconciler: only a deployment someone asked to register is registered, on any pass it is Ready."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.jobs import reconcile_deployments as rd
from tests.test_reconcile_pd import _db, _dep, _k8s, _obs, _stack
from tests.test_reconcile_resilience import _agg, _agg_k8s, _events

READY = dict(status="Ready", ready_replicas=2, service_cluster_ip="10.0.0.9")


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(rd, "send_deployment_event_notification", AsyncMock(return_value=False))
    monkeypatch.setattr(rd, "_ensure_catalog", AsyncMock())

    async def live_status(db, stack):
        return {"sync_status": "Synced", "health_status": stack._health, "status_message": None}

    monkeypatch.setattr(rd.llmd_stacks, "live_status", live_status)


def _litellm(created="m-1"):
    litellm = MagicMock()
    litellm.get_model_info = AsyncMock(return_value=[])
    litellm.create_model = AsyncMock(return_value={"model_info": {"id": created}})
    return litellm


def _refresh_setting(**values):
    async def refresh(row, **kw):
        for key, value in values.items():
            setattr(row, key, value)

    return AsyncMock(side_effect=refresh)


async def test_unrequested_ready_deployment_is_not_registered():
    dep, db, litellm = _agg(litellm_wanted=False), _db(), _litellm()
    transitions, registered = await rd._reconcile_aggregated(db, litellm, _agg_k8s(), dep)
    assert (transitions, registered) == (1, 0) and dep.status == "Ready" and dep.litellm_model_id is None
    litellm.create_model.assert_not_awaited()
    db.refresh.assert_not_awaited()  # no lock for a deployment nobody asked to register


async def test_unrequested_pd_deployment_is_not_registered_and_its_router_is_not_read():
    dep, db, litellm = _dep(litellm_wanted=False), _db(stack=_stack(host="r.example.com")), _litellm()
    await rd._reconcile_pd(db, litellm, _k8s(_obs(1, 1), _obs(2, 2)), dep)
    assert dep.status == "Ready" and dep.status_message is None and dep.litellm_model_id is None
    litellm.create_model.assert_not_awaited()
    db.get.assert_not_awaited()


async def test_request_made_while_already_ready_registers_on_the_next_pass():
    dep, db, litellm = _agg(**READY), _db(), _litellm()
    transitions, registered = await rd._reconcile_aggregated(db, litellm, _agg_k8s(), dep)
    assert (transitions, registered) == (0, 1) and dep.litellm_model_id == "m-1"
    assert _events(db) == ["LitellmRegistered"]


async def test_request_cancelled_during_the_pass_is_not_registered():
    dep, db, litellm = _agg(), _db(), _litellm()  # becomes Ready in this pass
    db.refresh = _refresh_setting(litellm_wanted=False)
    _, registered = await rd._reconcile_aggregated(db, litellm, _agg_k8s(), dep)
    assert registered == 0 and dep.litellm_model_id is None and _events(db) == ["StatusChanged"]
    litellm.create_model.assert_not_awaited()
    db.refresh.assert_awaited_once_with(
        dep, attribute_names=["litellm_wanted", "litellm_model_id"], with_for_update=True
    )


async def test_registration_made_by_the_api_during_the_pass_is_kept():
    dep, db, litellm = _agg(**READY), _db(), _litellm()
    db.refresh = _refresh_setting(litellm_model_id="api-id")
    _, registered = await rd._reconcile_aggregated(db, litellm, _agg_k8s(), dep)
    assert registered == 0 and dep.litellm_model_id == "api-id"
    litellm.create_model.assert_not_awaited()


async def test_pd_registers_although_no_pass_ever_saw_it_waiting_for_the_router():
    dep, db, litellm = _dep(**READY), _db(stack=_stack(host="r.example.com")), _litellm("pd-1")
    transitions, registered = await rd._reconcile_pd(db, litellm, _k8s(_obs(1, 1), _obs(2, 2)), dep)
    assert (transitions, registered) == (0, 1) and dep.litellm_model_id == "pd-1"


async def test_pd_request_cancelled_during_the_pass_is_not_registered():
    dep, db, litellm = _dep(), _db(stack=_stack(host="r.example.com")), _litellm()  # becomes Ready in this pass
    db.refresh = _refresh_setting(litellm_wanted=False)
    _, registered = await rd._reconcile_pd(db, litellm, _k8s(_obs(1, 1), _obs(2, 2)), dep)
    assert registered == 0 and dep.litellm_model_id is None
    litellm.create_model.assert_not_awaited()


async def test_an_unregistration_ends_a_recorded_failure():
    db = _db()
    await rd._registration_failed(db, _agg())
    params = db.scalar.await_args.args[0].compile().params
    outcomes = next(value for value in params.values() if isinstance(value, list | tuple))
    assert set(outcomes) == {"LitellmRegistered", "LitellmRegisterFailed", "LitellmUnregistered"}


async def test_pd_stale_router_wait_is_dropped_once_nobody_asks_for_registration():
    waiting = {"ready": False, "reason": "OutOfSync", "api_base": None}
    dep = _dep(litellm_wanted=False, status="Ready", pd_status={"router": waiting})
    db, litellm = _db(stack=_stack(host="r.example.com")), _litellm()
    await rd._reconcile_pd(db, litellm, _k8s(_obs(1, 1), _obs(2, 2)), dep)
    assert dep.pd_status["router"] == {}
    db.get.assert_not_awaited()
    litellm.create_model.assert_not_awaited()


async def test_pd_known_router_address_of_a_registered_deployment_is_kept():
    known = {"ready": True, "reason": None, "api_base": "http://r"}
    dep = _dep(status="Ready", litellm_model_id="m-1", pd_status={"router": known})
    db, litellm = _db(stack=_stack(host="r.example.com")), _litellm()
    await rd._reconcile_pd(db, litellm, _k8s(_obs(1, 1), _obs(2, 2)), dep)
    assert dep.pd_status["router"] == known
    litellm.create_model.assert_not_awaited()

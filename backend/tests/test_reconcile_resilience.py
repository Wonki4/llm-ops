"""Reconciler: a failed LiteLLM registration is retried, and one deployment's
failure does not discard the rest of the pass."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.jobs import reconcile_deployments as rd
from tests.test_reconcile_pd import _db, _dep, _k8s, _obs, _stack


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(rd, "send_deployment_event_notification", AsyncMock(return_value=False))
    monkeypatch.setattr(rd, "_ensure_catalog", AsyncMock())

    async def live_status(db, stack):
        return {"sync_status": "Synced", "health_status": stack._health, "status_message": None}

    monkeypatch.setattr(rd.llmd_stacks, "live_status", live_status)


def _agg(**kw):
    base = dict(
        model_name="agg", serving_mode="aggregated", router_stack_id=None, pd_config=None,
        ingress_host="agg.example.com",
    )
    return _dep(**{**base, **kw})


def _events(db):
    return [a.args[0].event_type for a in db.add.call_args_list if getattr(a.args[0], "event_type", None)]


def _agg_k8s(ready=2, desired=2):
    k8s = MagicMock()
    k8s.read_deployment_status = AsyncMock(return_value=_obs(ready, desired))
    k8s.read_service_cluster_ip = AsyncMock(return_value="10.0.0.9")
    return k8s


def _pending_from_events(db):
    """Stand-in for the event query: the last registration outcome recorded on this db."""

    async def pending(_db, _dep):
        outcomes = [e for e in _events(db) if e in ("LitellmRegistered", "LitellmRegisterFailed")]
        return bool(outcomes) and outcomes[-1] == "LitellmRegisterFailed"

    return pending


async def test_aggregated_failed_registration_is_retried_without_repeating_the_event(monkeypatch):
    dep, db = _agg(), _db()
    monkeypatch.setattr(rd, "_registration_failed", _pending_from_events(db))
    litellm = MagicMock()
    litellm.get_model_info = AsyncMock(return_value=[])
    litellm.create_model = AsyncMock(
        side_effect=[RuntimeError("down"), RuntimeError("down"), {"model_info": {"id": "m-1"}}]
    )
    k8s = _agg_k8s()

    await rd._reconcile_aggregated(db, litellm, k8s, dep)
    assert _events(db) == ["StatusChanged", "LitellmRegisterFailed"]
    await rd._reconcile_aggregated(db, litellm, k8s, dep)  # still failing: retried, no second event
    assert litellm.create_model.await_count == 2
    assert _events(db) == ["StatusChanged", "LitellmRegisterFailed"]
    _, registered = await rd._reconcile_aggregated(db, litellm, k8s, dep)
    assert registered == 1 and dep.litellm_model_id == "m-1"
    assert _events(db)[-1] == "LitellmRegistered"
    await rd._reconcile_aggregated(db, litellm, k8s, dep)
    assert litellm.create_model.await_count == 3


async def test_ready_deployment_unregistered_on_purpose_is_left_alone(monkeypatch):
    """No pending failure (e.g. an update dropped the entry): only a Ready transition registers."""
    dep, db = _agg(status="Ready", ready_replicas=2, service_cluster_ip="10.0.0.9"), _db()
    monkeypatch.setattr(rd, "_registration_failed", AsyncMock(return_value=False))
    litellm = MagicMock()
    litellm.get_model_info = AsyncMock(return_value=[])
    litellm.create_model = AsyncMock()
    await rd._reconcile_aggregated(db, litellm, _agg_k8s(), dep)
    litellm.create_model.assert_not_awaited()


async def test_pd_failed_registration_is_retried_without_repeating_the_event(monkeypatch):
    dep, db = _dep(), _db(stack=_stack(host="r.example.com"))
    monkeypatch.setattr(rd, "_registration_failed", _pending_from_events(db))
    litellm = MagicMock()
    litellm.get_model_info = AsyncMock(return_value=[])
    litellm.create_model = AsyncMock(side_effect=[RuntimeError("down"), {"model_info": {"id": "pd-1"}}])
    k8s = _k8s(_obs(1, 1), _obs(2, 2))
    await rd._reconcile_pd(db, litellm, k8s, dep)
    assert _events(db) == ["StatusChanged", "LitellmRegisterFailed"]
    _, registered = await rd._reconcile_pd(db, litellm, k8s, dep)
    assert registered == 1 and dep.litellm_model_id == "pd-1"
    assert _events(db) == ["StatusChanged", "LitellmRegisterFailed", "LitellmRegistered"]


async def test_one_failing_deployment_does_not_discard_the_pass(monkeypatch):
    broken, healthy = _agg(model_name="broken"), _agg(model_name="agg")
    db = _db()
    rows = MagicMock()
    rows.scalars.return_value.all.return_value = [broken, healthy]
    db.execute = AsyncMock(return_value=rows)
    db.commit = AsyncMock()
    rolled_back = []

    class _Savepoint:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, *a):
            if exc_type:
                rolled_back.append(exc_type)
            return False

    db.begin_nested = MagicMock(side_effect=lambda: _Savepoint())

    class _Session:
        async def __aenter__(self):
            return db

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(rd, "async_session_factory", lambda: _Session())
    monkeypatch.setattr(rd, "_registration_failed", AsyncMock(return_value=False))
    k8s = _agg_k8s()

    async def read(ns, name):
        if "broken" in name:
            raise RuntimeError("unexpected payload")
        return _obs(2, 2)

    k8s.read_deployment_status = AsyncMock(side_effect=read)
    monkeypatch.setattr(rd, "k8s_for_cluster", AsyncMock(return_value=k8s))
    litellm = MagicMock()
    litellm.get_model_info = AsyncMock(return_value=[])
    litellm.create_model = AsyncMock(return_value={"model_info": {"id": "agg-1"}})
    monkeypatch.setattr(rd, "LiteLLMClient", lambda: litellm)

    out = await rd.reconcile_once()

    assert out == {"polled": 2, "transitions": 1, "registered": 1}
    assert healthy.status == "Ready" and healthy.litellm_model_id == "agg-1"
    assert rolled_back == [RuntimeError]  # only the broken deployment's changes are undone
    db.commit.assert_awaited_once()


async def test_registration_created_but_unconfirmed_is_adopted_not_duplicated(monkeypatch):
    """LiteLLM stored the entry but the reply was lost: the retry finds it by its stable id."""
    dep, db = _agg(), _db()
    monkeypatch.setattr(rd, "_registration_failed", _pending_from_events(db))
    stored: list[dict] = []

    async def create(**kw):
        stored.append({"model_name": kw["model_name"], "model_info": {"id": kw["model_id"]}})
        raise TimeoutError("reply lost")

    litellm = MagicMock()
    litellm.get_model_info = AsyncMock(return_value=[])
    litellm.create_model = AsyncMock(side_effect=create)
    litellm.get_model_info = AsyncMock(side_effect=lambda: list(stored))
    k8s = _agg_k8s()

    await rd._reconcile_aggregated(db, litellm, k8s, dep)
    assert dep.litellm_model_id is None and len(stored) == 1
    _, registered = await rd._reconcile_aggregated(db, litellm, k8s, dep)

    assert registered == 1 and dep.litellm_model_id == stored[0]["model_info"]["id"]
    assert litellm.create_model.await_count == 1 and len(stored) == 1


async def test_registration_repeated_after_a_rollback_reuses_the_same_entry():
    """The row forgot a successful registration (its savepoint rolled back): same id, no second entry."""
    stored: list[dict] = []

    async def create(**kw):
        entry = {"model_name": kw["model_name"], "model_info": {"id": kw["model_id"]}}
        stored.append(entry)
        return entry

    litellm = MagicMock()
    litellm.get_model_info = AsyncMock(return_value=[])
    litellm.create_model = AsyncMock(side_effect=create)
    litellm.get_model_info = AsyncMock(side_effect=lambda: list(stored))
    dep = _agg()

    first = await rd._register_with_litellm(litellm, dep, idempotent=True)
    second = await rd._register_with_litellm(litellm, dep, idempotent=True)  # dep.litellm_model_id still unset

    assert first == second and len(stored) == 1
    dep.ingress_host = "moved.example.com"  # what LiteLLM must be told changed: a new entry, not the stale one
    assert await rd._register_with_litellm(litellm, dep, idempotent=True) != first

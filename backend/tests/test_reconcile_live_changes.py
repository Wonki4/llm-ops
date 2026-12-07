"""Reconciler: replica counts follow the cluster, and engine changes made there are recorded once."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.jobs import reconcile_deployments as rd
from tests.test_live_changes import live_state
from tests.test_reconcile_pd import _db, _dep, _k8s, _obs
from tests.test_reconcile_resilience import _agg, _agg_k8s, _events


@pytest.fixture(autouse=True)
def notifier(monkeypatch):
    sent = AsyncMock(return_value=True)
    monkeypatch.setattr(rd, "send_deployment_event_notification", sent)
    monkeypatch.setattr(rd, "_ensure_catalog", AsyncMock())
    return sent


def _ready(**kw):
    """A Ready, registered row: only replica counts and live changes can move."""
    base = dict(status="Ready", ready_replicas=2, service_cluster_ip="10.0.0.9", litellm_model_id="m-1")
    return _agg(**{**base, "live_changes": None, **kw})


def _pd_ready(**kw):
    status = {"ready": 1, "desired": 1, "status": "Ready", "message": None}
    base = dict(
        status="Ready",
        ready_replicas=1,
        service_cluster_ip="10.0.0.9",
        litellm_model_id="m-1",
        pd_config={"prefill": {"replicas": 1}, "decode": {"replicas": 1}},
        pd_status={"prefill": status, "decode": status, "router": {}},
    )
    return _dep(**{**base, "live_changes": None, **kw})


def _observing(*observations):
    k8s = _agg_k8s()
    k8s.read_deployment_status = AsyncMock(side_effect=list(observations))
    return k8s


def _messages(db, event_type):
    return [a.args[0].message for a in db.add.call_args_list if getattr(a.args[0], "event_type", None) == event_type]


# ─── replica counts ───────────────────────────────────────────────────────────


async def test_a_cluster_scale_is_ready_and_the_row_follows():
    dep, db = _ready(replicas=2), _db()
    await rd._reconcile_aggregated(db, MagicMock(), _observing(_obs(3, 3)), dep)
    assert dep.status == "Ready" and dep.replicas == 3 and dep.ready_replicas == 3
    assert _events(db) == []


async def test_a_pd_pool_count_follows_the_cluster():
    dep, db = _pd_ready(), _db()
    before = dep.pd_config
    await rd._reconcile_pd(db, MagicMock(), _k8s(_obs(1, 1), _obs(2, 2)), dep)
    assert dep.status == "Ready"
    assert dep.pd_config["decode"]["replicas"] == 2 and dep.pd_status["decode"]["desired"] == 2
    assert dep.pd_config["prefill"] == {"replicas": 1} and dep.pd_status["prefill"]["desired"] == 1
    assert before["decode"] == {"replicas": 1}  # a new dict, so the ORM sees the change


async def test_pool_settings_saved_during_the_pass_survive_the_count():
    """The pass read the row before its cluster reads, and the counts share a column with the settings."""
    dep, db = _pd_ready(), _db()
    saved = {"prefill": {"replicas": 1}, "decode": {"replicas": 1, "engine_args": {"max-num-seqs": 128}}}

    async def reread(row, attribute_names=None, with_for_update=None):
        row.pd_config = saved

    db.refresh = AsyncMock(side_effect=reread)
    await rd._reconcile_pd(db, MagicMock(), _k8s(_obs(1, 1), _obs(2, 2)), dep)
    assert dep.pd_config["decode"] == {"replicas": 2, "engine_args": {"max-num-seqs": 128}}
    db.refresh.assert_awaited_once_with(dep, attribute_names=["pd_config"], with_for_update=True)
    assert saved["decode"]["replicas"] == 1  # a new dict, so the ORM sees the change


async def test_matching_pool_counts_read_nothing_again():
    dep, db = _pd_ready(), _db()
    db.refresh = AsyncMock()
    await rd._reconcile_pd(db, MagicMock(), _k8s(_obs(1, 1), _obs(1, 1)), dep)
    db.refresh.assert_not_awaited()


async def test_a_missing_pool_keeps_the_count_the_portal_has():
    dep, db = _pd_ready(), _db()
    await rd._reconcile_pd(db, MagicMock(), _k8s(_obs(1, 1), None), dep)
    assert dep.pd_config["decode"] == {"replicas": 1} and dep.pd_status["decode"]["status"] == "Missing"


# ─── live changes ─────────────────────────────────────────────────────────────


async def test_a_live_change_is_stored_and_alerted_once(notifier):
    dep, db = _ready(), _db()
    observation = {**_obs(2, 2), **live_state(dep, image="vllm:hotfix")}
    k8s = _observing(observation, observation)
    await rd._reconcile_aggregated(db, MagicMock(), k8s, dep)
    await rd._reconcile_aggregated(db, MagicMock(), k8s, dep)
    assert _events(db) == ["LiveChanged"] and notifier.await_count == 1
    assert dep.live_changes["basis"] == "rendered" and dep.live_changes["detected_at"]
    assert dep.live_changes["pools"]["main"]["image"]["cluster"] == "vllm:hotfix"
    # Events go to Slack: they say what changed, never the values.
    assert _messages(db, "LiveChanged") == ["Changed in the cluster outside the portal: main: image"]
    assert notifier.await_args.kwargs["severity"] == "warning"


async def test_a_different_edit_alerts_again(notifier):
    dep, db = _ready(), _db()
    first = {**_obs(2, 2), **live_state(dep, image="vllm:hotfix")}
    second = {**_obs(2, 2), **live_state(dep, image="vllm:hotfix-2")}
    k8s = _observing(first, second)
    await rd._reconcile_aggregated(db, MagicMock(), k8s, dep)
    detected = dep.live_changes["live_hash"]
    await rd._reconcile_aggregated(db, MagicMock(), k8s, dep)
    assert _events(db) == ["LiveChanged", "LiveChanged"] and notifier.await_count == 2
    assert dep.live_changes["live_hash"] != detected


async def test_clearing_records_info_without_slack(notifier):
    stored = {"basis": "applied", "live_hash": "abcd", "detected_at": "t", "pools": {"main": {}}}
    dep, db = _ready(live_changes=stored), _db()
    await rd._reconcile_aggregated(db, MagicMock(), _observing({**_obs(2, 2), **live_state(dep)}), dep)
    assert dep.live_changes is None and _events(db) == ["LiveChangesCleared"]
    assert _messages(db, "LiveChangesCleared") == ["The cluster matches the portal again"]
    notifier.assert_not_awaited()


async def test_a_pd_change_names_only_its_pool():
    dep, db = _pd_ready(), _db()
    prefill = {**_obs(1, 1), **live_state(dep, pool="prefill")}
    decode = {**_obs(1, 1), **live_state(dep, pool="decode", image="vllm:hotfix")}
    await rd._reconcile_pd(db, MagicMock(), _k8s(prefill, decode), dep)
    assert set(dep.live_changes["pools"]) == {"decode"}
    assert _messages(db, "LiveChanged") == ["Changed in the cluster outside the portal: decode: image"]


async def test_a_pool_that_was_not_read_keeps_what_is_stored():
    """A missing pool says nothing about its changes: neither cleared nor reported again."""
    stored = {"basis": "applied", "live_hash": "abcd", "detected_at": "t", "pools": {"decode": {}}}
    dep, db = _pd_ready(live_changes=stored), _db()
    prefill = {**_obs(1, 1), **live_state(dep, pool="prefill")}
    await rd._reconcile_pd(db, MagicMock(), _k8s(prefill, None), dep)
    assert dep.live_changes == stored
    assert "LiveChangesCleared" not in _events(db) and "LiveChanged" not in _events(db)


async def test_the_reconciler_only_reads_the_cluster():
    """An attribute outside the two reads would raise: the pass never writes to the cluster."""
    dep, db = _ready(), _db()
    k8s = MagicMock(spec=["read_deployment_status", "read_service_cluster_ip"])
    k8s.read_deployment_status = AsyncMock(return_value={**_obs(3, 3), **live_state(dep, image="vllm:hotfix")})
    k8s.read_service_cluster_ip = AsyncMock(return_value="10.0.0.9")
    await rd._reconcile_aggregated(db, MagicMock(), k8s, dep)
    assert dep.live_changes and dep.replicas == 3

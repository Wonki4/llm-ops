"""Deployments created before the short ``-dep`` / ``-svc`` / ``-ing`` names keep
their original Kubernetes object names, and the reconciler finds them."""

import types
from unittest.mock import AsyncMock, MagicMock

import pytest
from kubernetes_asyncio.client.exceptions import ApiException

from app.jobs import reconcile_deployments as rd
from app.services import pd_serving
from app.services.model_deployment_manifests import build_all, k8s_resource_names
from tests.test_reconcile_pd import _db, _dep, _obs


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(rd, "send_deployment_event_notification", AsyncMock(return_value=False))
    monkeypatch.setattr(rd, "_ensure_catalog", AsyncMock())
    monkeypatch.setattr(rd, "_registration_failed", AsyncMock(return_value=False))


def _agg(**kw):
    base = dict(
        model_name="cpu-demo", serving_mode="aggregated", router_stack_id=None, pd_config=None,
        ingress_host="cpu-demo.example.com",
    )
    return _dep(**{**base, **kw})


def _row(name, **kw):
    return types.SimpleNamespace(model_name=name, serving_mode="aggregated", pd_config=None, **kw)


def _events(db):
    return [a.args[0].event_type for a in db.add.call_args_list if getattr(a.args[0], "event_type", None)]


def _owned(model, owner="litellm-portal"):
    return {"llm-ops/managed-by": owner, "llm-ops/model-name": model}


def _k8s(existing: dict, labels: dict | None = None):
    """K8s mock: ``existing`` maps Deployment names to their observed status.

    ``labels`` maps names to their metadata labels; by default every object
    carries the portal's labels for the model in its name.
    """

    async def read(ns, name):
        if name not in existing:
            raise ApiException(status=404)
        return existing[name]

    async def read_object(ns, name):
        if name not in existing:
            return None
        default = _owned(name.split("-prefill-")[0].split("-decode-")[0].removesuffix("-deployment"))
        return {"name": name, "labels": (labels or {}).get(name, default)}

    k8s = MagicMock()
    k8s.read_deployment_status = AsyncMock(side_effect=read)
    k8s.read_deployment = AsyncMock(side_effect=read_object)
    k8s.read_service_cluster_ip = AsyncMock(return_value="10.0.0.9")
    return k8s


# ─── names ────────────────────────────────────────────────────────────────────


def test_current_names_are_the_default():
    assert k8s_resource_names(_row("cpu-demo")) == {
        "deployment": "cpu-demo-dep", "service": "cpu-demo-svc", "ingress": "cpu-demo-ing",
    }


@pytest.mark.parametrize(
    "model, stem", [("cpu-demo", "cpu-demo"), ("Org/My_Model.v2", "org-my-model-v2")]
)
def test_legacy_rows_keep_their_original_names(model, stem):
    assert k8s_resource_names(_row(model, legacy_names=True)) == {
        "deployment": f"{stem}-deployment", "service": f"{stem}-service", "ingress": f"{stem}-ingress",
    }


def test_legacy_pd_rows_keep_their_original_role_names():
    dep = _dep(model_name="Glm_4", legacy_names=True)
    assert pd_serving.role_resource_names(dep) == {
        "prefill_deployment": "glm-4-prefill-deployment",
        "prefill_service": "glm-4-prefill-service",
        "decode_deployment": "glm-4-decode-deployment",
        "decode_service": "glm-4-decode-service",
    }
    assert k8s_resource_names(dep) == pd_serving.role_resource_names(dep)


def test_manifests_of_a_legacy_row_target_the_existing_objects():
    """An update must patch the objects that exist, not create a second set."""
    dep = _agg(legacy_names=True, model_path="/models/cpu-demo")
    names = {(d["kind"], d["metadata"]["name"]) for d in build_all(dep)}
    assert {("Deployment", "cpu-demo-deployment"), ("Service", "cpu-demo-service"),
            ("Ingress", "cpu-demo-ingress")} <= names
    assert not any(name.endswith(("-dep", "-svc", "-ing")) for _, name in names)


def test_pd_manifests_of_a_legacy_row_target_the_existing_objects():
    dep = _dep(legacy_names=True)
    names = {(d["kind"], d["metadata"]["name"]) for d in build_all(dep, sidecar_image="sidecar:test")}
    assert {("Deployment", "glm-prefill-deployment"), ("Deployment", "glm-decode-deployment"),
            ("Service", "glm-prefill-service"), ("Service", "glm-decode-service")} <= names
    assert not any(name.endswith(("-pf", "-dc")) for _, name in names)


# ─── reconciler adoption ──────────────────────────────────────────────────────


async def test_reconciler_adopts_a_deployment_that_exists_under_its_legacy_name():
    dep, db = _agg(status="Missing", legacy_names=False), _db()
    litellm = MagicMock()
    litellm.get_model_info = AsyncMock(return_value=[])
    litellm.create_model = AsyncMock(return_value={"model_info": {"id": "m-1"}})

    await rd._reconcile_aggregated(db, litellm, _k8s({"cpu-demo-deployment": _obs(2, 2)}), dep)

    assert dep.legacy_names is True
    assert dep.status == "Ready" and dep.ready_replicas == 2
    assert "LegacyNamesAdopted" in _events(db)


async def test_reconciler_reports_missing_when_neither_name_exists():
    dep, db = _agg(status="Ready", legacy_names=False), _db()
    transitions, _ = await rd._reconcile_aggregated(db, MagicMock(), _k8s({}), dep)
    assert transitions == 1 and dep.status == "Missing" and dep.legacy_names is False
    assert _events(db) == ["MissingFromCluster"]


async def test_reconciler_prefers_the_current_name_and_never_probes_the_legacy_one():
    dep, db = _agg(status="Ready", ready_replicas=2, service_cluster_ip="10.0.0.9", legacy_names=False), _db()
    k8s = _k8s({"cpu-demo-dep": _obs(2, 2), "cpu-demo-deployment": _obs(1, 1)})
    await rd._reconcile_aggregated(db, MagicMock(), k8s, dep)
    assert dep.legacy_names is False
    assert [c.args[1] for c in k8s.read_deployment_status.await_args_list] == ["cpu-demo-dep"]


async def test_reconciler_adopts_legacy_pd_pools(monkeypatch):
    dep, db = _dep(status="Missing", router_stack_id=None, legacy_names=False), _db()
    k8s = _k8s({"glm-prefill-deployment": _obs(1, 1), "glm-decode-deployment": _obs(2, 2)})
    await rd._reconcile_pd(db, MagicMock(), k8s, dep)
    assert dep.legacy_names is True and dep.status == "Ready"
    assert dep.pd_status["decode"]["ready"] == 2 and "LegacyNamesAdopted" in _events(db)


@pytest.mark.parametrize(
    "labels",
    [
        {},  # someone else's Deployment that happens to have this name
        {"llm-ops/managed-by": "helm", "llm-ops/model-name": "cpu-demo"},
        _owned("cpu_demo"),  # the portal's, but another model whose legacy name collides
    ],
)
async def test_reconciler_never_adopts_an_object_it_does_not_own(labels):
    dep, db = _agg(status="Ready", legacy_names=False), _db()
    k8s = _k8s({"cpu-demo-deployment": _obs(2, 2)}, labels={"cpu-demo-deployment": labels})

    await rd._reconcile_aggregated(db, MagicMock(), k8s, dep)

    assert dep.legacy_names is False and dep.status == "Missing"
    assert "LegacyNamesAdopted" not in _events(db)


async def test_reconciler_adopts_objects_created_under_either_portal_owner():
    dep, db = _agg(status="Missing", legacy_names=False), _db()
    k8s = _k8s(
        {"cpu-demo-deployment": _obs(2, 2)}, labels={"cpu-demo-deployment": _owned("cpu-demo", "llm-ops-portal")}
    )
    litellm = MagicMock()
    litellm.get_model_info = AsyncMock(return_value=[])
    litellm.create_model = AsyncMock(return_value={"model_info": {"id": "m-1"}})
    await rd._reconcile_aggregated(db, litellm, k8s, dep)
    assert dep.legacy_names is True and dep.status == "Ready"

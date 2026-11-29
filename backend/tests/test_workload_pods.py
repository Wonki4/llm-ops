"""Pods behind a serving workload, as the deployment list shows them."""

import types
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

from kubernetes_asyncio.client.exceptions import ApiException

from app.api.model_deployments import _serialize
from app.db.models.custom_model_deployment import CustomModelDeployment
from app.services.workload_pods import list_workload_pods, pod_summary

NS = types.SimpleNamespace


def _container(ready=True, restarts=0, waiting=None, terminated=None):
    return NS(
        ready=ready, restart_count=restarts,
        state=NS(waiting=waiting and NS(reason=waiting), terminated=terminated and NS(reason=terminated)),
    )


def _pod(name="p-1", phase="Running", containers=None, node="node-a", deleting=False, init=None):
    return NS(
        metadata=NS(
            name=name, creation_timestamp=datetime(2026, 11, 1, tzinfo=UTC),
            deletion_timestamp=datetime(2026, 11, 2, tzinfo=UTC) if deleting else None,
        ),
        spec=NS(node_name=node),
        status=NS(phase=phase, container_statuses=containers, init_container_statuses=init),
    )


def test_running_pod_reports_ready_containers_and_node():
    out = pod_summary(_pod(containers=[_container(), _container(ready=False, restarts=2)]))
    assert out == {
        "name": "p-1", "status": "Running", "ready": 1, "containers": 2, "restarts": 2,
        "node": "node-a", "started_at": "2026-11-01T00:00:00+00:00",
    }


def test_waiting_reason_replaces_the_phase():
    out = pod_summary(_pod(containers=[_container(ready=False, restarts=5, waiting="CrashLoopBackOff")]))
    assert out["status"] == "CrashLoopBackOff" and out["ready"] == 0


def test_init_container_failure_is_reported():
    pod = _pod(phase="Pending", containers=[], init=[_container(ready=False, waiting="ImagePullBackOff")])
    assert pod_summary(pod)["status"] == "ImagePullBackOff"


def test_unscheduled_pod_has_no_node_and_no_containers():
    out = pod_summary(_pod(phase="Pending", containers=None, node=None))
    assert out["status"] == "Pending" and out["node"] is None and out["containers"] == 0


def test_deleting_pod_is_terminating():
    assert pod_summary(_pod(containers=[_container()], deleting=True))["status"] == "Terminating"


def _apis(deployments: dict, pods: dict):
    async def read(name, namespace, **kw):
        if name not in deployments:
            raise ApiException(status=404)
        return NS(spec=NS(selector=NS(match_labels=deployments[name])))

    async def list_pods(namespace, label_selector, **kw):
        return NS(items=pods.get(label_selector, []))

    apps, core = MagicMock(), MagicMock()
    apps.read_namespaced_deployment = AsyncMock(side_effect=read)
    core.list_namespaced_pod = AsyncMock(side_effect=list_pods)
    return apps, core


async def test_pods_are_listed_per_workload_by_its_selector():
    apps, core = _apis(
        {"glm-pf": {"role": "prefill"}, "glm-dc": {"role": "decode"}},
        {"role=prefill": [_pod("pf-0", containers=[_container()])],
         "role=decode": [_pod("dc-1", containers=[_container()]), _pod("dc-0", containers=[_container()])]},
    )
    out = await list_workload_pods(apps, core, "serving", ["glm-pf", "glm-dc"])
    assert [(p["workload"], p["name"]) for p in out] == [("glm-pf", "pf-0"), ("glm-dc", "dc-0"), ("glm-dc", "dc-1")]


async def test_a_workload_missing_from_the_cluster_has_no_pods():
    apps, core = _apis({}, {})
    assert await list_workload_pods(apps, core, "serving", ["gone-dep"]) == []
    core.list_namespaced_pod.assert_not_awaited()


def _row(**kw):
    return CustomModelDeployment(model_name="cpu-demo", namespace="default", image="img", replicas=1, **kw)


def test_deployment_payload_names_its_kubernetes_objects():
    assert _serialize(_row(legacy_names=False))["k8s_names"] == {
        "deployment": "cpu-demo-dep", "service": "cpu-demo-svc", "ingress": "cpu-demo-ing",
    }
    assert _serialize(_row(legacy_names=True))["k8s_names"]["deployment"] == "cpu-demo-deployment"

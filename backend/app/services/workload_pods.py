"""The pods behind a serving workload: one cheap status line per pod.

Unlike ``serving_diagnostics`` this reads no logs or events, so the deployment
list can ask for it whenever a row is opened.
"""

from kubernetes_asyncio import client
from kubernetes_asyncio.client.exceptions import ApiException

from app.clients.k8s import K8sClient


def pod_summary(pod) -> dict:
    """Status as ``kubectl get pods`` words it: a waiting/terminated reason wins over the phase."""
    containers = list(pod.status.container_statuses or [])
    states = list(pod.status.init_container_statuses or []) + containers
    status = pod.status.phase
    for state in states:
        reason = state.state and (state.state.waiting or state.state.terminated)
        if reason and reason.reason and not state.ready:
            status = reason.reason
            break
    if pod.metadata.deletion_timestamp:
        status = "Terminating"
    started = pod.metadata.creation_timestamp
    return {
        "name": pod.metadata.name,
        "status": status,
        "ready": sum(1 for c in containers if c.ready),
        "containers": len(containers),
        "restarts": sum(c.restart_count or 0 for c in states),
        "node": pod.spec.node_name,
        "started_at": started.isoformat() if started else None,
    }


async def list_workload_pods(apps, core, namespace: str, deployments: list[str]) -> list[dict]:
    """Pods selected by each named Deployment, tagged with it; a missing Deployment has none."""
    out: list[dict] = []
    for name in deployments:
        try:
            workload = await apps.read_namespaced_deployment(name, namespace, _request_timeout=5)
        except ApiException as exc:
            if exc.status == 404:
                continue
            raise
        labels = workload.spec.selector.match_labels
        if not labels:
            continue
        selector = ",".join(f"{key}={value}" for key, value in labels.items())
        pods = await core.list_namespaced_pod(namespace, label_selector=selector, _request_timeout=8)
        out.extend(
            {"workload": name, **pod_summary(pod)} for pod in sorted(pods.items, key=lambda p: p.metadata.name)
        )
    return out


async def workload_pods(k8s: K8sClient, namespace: str, deployments: list[str]) -> list[dict]:
    async with await k8s._api_client() as api:
        return await list_workload_pods(client.AppsV1Api(api), client.CoreV1Api(api), namespace, deployments)

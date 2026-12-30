"""A Kubernetes API that answers LIST from what a test puts in. Over HTTP, so pages, denials and delays are real."""

import asyncio
import json
from contextlib import asynccontextmanager
from itertools import count

from aiohttp import web
from aiohttp.test_utils import TestServer

from app.clients.k8s import K8sClient

GPU = "nvidia.com/gpu"
LONG_AGO = "2026-12-01T00:00:00Z"
_KINDS = {
    "nodes": "nodes",
    "pods": "pods",
    "services": "services",
    "ingresses": "ingresses",
    "deployments": "deployments",
}
_uid = count(1)


class PlayedCluster:
    def __init__(self):
        self.nodes, self.pods, self.services, self.ingresses, self.deployments = [], [], [], [], []
        self.denied = set()  # "pods" (all namespaces), "pods/ns" or "nodes"
        self.broken = {}  # the same names, with the status they answer
        self.wait = 0.0  # until an answer begins
        self.drip = 0.0  # from its beginning to its end
        self.asked = []  # (kind, namespace, query)
        self.url = ""

    # ─── what is in it ───

    def node(self, name, gpus=8, *, label="H200", ready=True, cordoned=False, resource=GPU, uid=None, **labels):
        self.nodes.append({
            "metadata": {
                "name": name, "uid": uid or f"uid-{name}-{next(_uid)}",
                "labels": ({"gpu-type": label} if label else {}) | labels,
            },
            "spec": {"unschedulable": True} if cordoned else {},
            "status": {
                "allocatable": {"cpu": "64"} | ({resource: str(gpus)} if gpus else {}),
                "conditions": [{"type": "Ready", "status": "True" if ready else "Unknown"}],
            },
        })

    def pod(
        self, name, ns="serving", *, node=None, gpus=0, labels=None, owner=None, image="nginx:1", ready=True,
        phase=None, reason=None, message=None, since=LONG_AGO, placed=LONG_AGO, ending=False, selector=None,
        resource=GPU, init=(),
    ):
        """``owner`` is (kind, name). ``reason`` is why it waits: Unschedulable, or what its container says."""
        labels = dict(labels or {})
        waiting = {"state": {"waiting": {"reason": reason, "message": message}}} if reason and node else {}
        meta = {"name": name, "namespace": ns, "labels": labels}
        if owner:
            kind, owner_name = owner
            if kind == "Deployment":
                labels.setdefault("pod-template-hash", "5d9c")
                kind, owner_name = "ReplicaSet", f"{owner_name}-{labels['pod-template-hash']}"
            meta["ownerReferences"] = [
                {"kind": "Audit", "name": "other"}, {"kind": kind, "name": owner_name, "controller": True},
            ]
        if ending:
            meta["deletionTimestamp"] = LONG_AGO
        self.pods.append({
            "metadata": meta,
            "spec": {
                "containers": [_container(image, gpus, resource)], "initContainers": list(init),
                "nodeSelector": selector or {}, **({"nodeName": node} if node else {}),
            },
            "status": {
                "phase": phase or ("Running" if node else "Pending"),
                "conditions": [
                    {"type": "PodScheduled", "status": "True" if node else "False", "lastTransitionTime": placed}
                    | ({} if node else {"reason": reason, "message": message}),
                    *([{"type": "Ready", "status": "True" if ready else "False", "lastTransitionTime": since}]
                      if node else []),
                ],
                "containerStatuses": [{"name": "main", **waiting}] if node else [],
            },
        })

    def deployment(self, name, ns="serving", *, replicas=1, labels=None, image="vllm/vllm-openai:v1", gpus=0):
        self.deployments.append({
            "metadata": {"name": name, "namespace": ns},
            "spec": {
                "replicas": replicas,
                "template": {"metadata": {"labels": labels or {}}, "spec": {"containers": [_container(image, gpus)]}},
            },
        })

    def serve(self, name, ns="serving", *, nodes=(), gpus=8, labels=None, image="vllm/vllm-openai:v1", replicas=None):
        """A Deployment with a ready pod on each of ``nodes``."""
        labels = labels or {"app": name}
        self.deployment(name, ns, replicas=len(nodes) if replicas is None else replicas, labels=labels, image=image,
                        gpus=gpus)
        for n, node in enumerate(nodes):
            self.pod(f"{name}-5d9c-{n}", ns, node=node, gpus=gpus, labels=labels, owner=("Deployment", name),
                     image=image)

    def service(self, name, ns="serving", selector=None):
        self.services.append({"metadata": {"name": name, "namespace": ns}, "spec": {"selector": selector or {}}})

    def ingress(self, name, host, service, ns="serving", path="/"):
        backend = {"service": {"name": service, "port": {"number": 80}}}
        self.ingresses.append({
            "metadata": {"name": name, "namespace": ns},
            "spec": {"rules": [{"host": host, "http": {"paths": [
                {"path": path, "pathType": "Prefix", "backend": backend}]}}]},
        })

    # ─── the API ───

    async def _list(self, request):
        parts = request.path.strip("/").split("/")
        ns = parts[parts.index("namespaces") + 1] if "namespaces" in parts else None
        kind = _KINDS[parts[-1]]
        name = f"{kind}/{ns}" if ns else kind
        self.asked.append((kind, ns, dict(request.query)))
        if self.wait:
            await asyncio.sleep(self.wait)
        if name in self.denied:
            return web.json_response({"kind": "Status", "code": 403}, status=403)
        if name in self.broken:
            return web.json_response({"kind": "Status"}, status=self.broken[name])
        items = [i for i in getattr(self, kind) if ns is None or i["metadata"].get("namespace") == ns]
        if "status.phase!=Succeeded" in request.query.get("fieldSelector", ""):
            items = [i for i in items if i["status"]["phase"] not in ("Succeeded", "Failed")]
        start = int(request.query.get("continue") or 0)
        end = start + int(request.query.get("limit") or len(items) or 1)
        more = {"continue": str(end)} if end < len(items) else {}
        body = json.dumps({"metadata": more, "items": items[start:end]})
        response = web.StreamResponse(headers={"Content-Type": "application/json"})
        await response.prepare(request)
        if self.drip:
            await response.write(body[:1].encode())
            await asyncio.sleep(self.drip)
        await response.write(body[1 if self.drip else 0:].encode())
        return response

    def client(self) -> K8sClient:
        config = {
            "apiVersion": "v1", "kind": "Config", "current-context": "played",
            "clusters": [{"name": "played", "cluster": {"server": self.url}}],
            "users": [{"name": "played", "user": {"token": "played"}}],
            "contexts": [{"name": "played", "context": {"cluster": "played", "user": "played"}}],
        }
        return K8sClient(kubeconfig=config, context="played")

    @asynccontextmanager
    async def running(self):
        app = web.Application()
        app.router.add_get("/{path:.*}", self._list)
        server = TestServer(app)
        await server.start_server()
        self.url = str(server.make_url("")).rstrip("/")
        try:
            yield self
        finally:
            await server.close()


def _container(image, gpus=0, resource=GPU, **more):
    return {"name": "main", "image": image, "resources": {"requests": {resource: str(gpus)} if gpus else {}}, **more}

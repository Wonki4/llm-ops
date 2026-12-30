"""What the board needs of one cluster: its GPUs, who holds them, what is wrong, and how its servers are reached.

Large clusters have thousands of pods, and the worker that reads them has little memory. So the lists are read as
plain JSON, a page at a time, and of each page only a few values are kept, added up per deployment.
"""

import asyncio
import json
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

from kubernetes_asyncio import client
from kubernetes_asyncio.client.exceptions import ApiException

from app.clients.k8s import K8sClient, _quantity_int
from app.services.external_servings import _detect_engine

logger = logging.getLogger(__name__)

PAGE = 200  # items. Larger ones hold up the other jobs of the worker while they are parsed
_ASKED_AT_ONCE = 8  # lists of single namespaces, per cluster
_PAGES = 2  # in memory at once, per cluster
_ANSWER = 15  # seconds
_ENDED = ("Succeeded", "Failed")
_ACTIVE = "status.phase!=Succeeded,status.phase!=Failed"
_TOO_LONG = timedelta(minutes=30)  # to get ready, large models included
_SHOWN, _MESSAGE = 5, 400  # pods per trouble, characters per message
POD_NAME = "statefulset.kubernetes.io/pod-name"
_LWS = "leaderworkerset.sigs.k8s.io"
# Labels that differ between the pods of one owner, or between its revisions only by a hash.
_PER_POD = {
    "pod-template-hash", "controller-revision-hash", POD_NAME, "apps.kubernetes.io/pod-index",
    "job-name", "controller-uid", "batch.kubernetes.io/job-name", "batch.kubernetes.io/controller-uid",
    *(f"{_LWS}/{of}" for of in ("group-index", "group-key", "worker-index", "template-revision-hash")),
}
_REASONS = {"CrashLoopBackOff": "crash", "ImagePullBackOff": "image", "ErrImagePull": "image"}


@dataclass(frozen=True)
class GpuNaming:
    """How the GPUs of a cluster are called: by profile, else by the value of the cluster's label."""

    label_key: str
    names: tuple[tuple[str, str, str, str], ...]  # label key, label value, resource, name of the profile
    resources: tuple[str, ...]

    def type_of(self, labels: dict, resource: str) -> str | None:
        fit = {of == resource: name for key, value, of, name in reversed(self.names) if labels.get(key) == value}
        return fit.get(True) or fit.get(False) or labels.get(self.label_key)


@dataclass(frozen=True, slots=True)
class Pod:
    """One that may be busy: it holds GPUs or runs an engine."""

    owner: tuple[str, str, str]  # namespace, kind and name of the workload
    gpus: dict[str, int]  # by type and resource
    serves: bool  # of a server on many nodes only the first pod answers


def shared_labels(labels: dict) -> dict:
    """Without those that tell the pods of one owner apart."""
    return {k: v for k, v in labels.items() if k not in _PER_POD}


def pool_key(type_: str | None, resource: str) -> str:
    return f"{type_ or ''}|{resource}"


def _requests(container: dict, resource: str) -> int:
    return _quantity_int(((container.get("resources") or {}).get("requests") or {}).get(resource))


def _gpus(spec: dict, resource: str) -> int:
    """What a pod holds: all containers together, or the largest of those that run before them."""
    running = [*(spec.get("containers") or [])]
    before = [0]
    for container in spec.get("initContainers") or []:
        if container.get("restartPolicy") == "Always":
            running.append(container)
        else:
            before.append(_requests(container, resource))
    return max(sum(_requests(c, resource) for c in running), *before)


def _conditions(status: dict) -> dict[str, dict]:
    return {c["type"]: c for c in status.get("conditions") or []}


def _is_ready(status: dict) -> bool:
    return _conditions(status).get("Ready", {}).get("status") == "True"


def _owner(meta: dict) -> tuple[str, str]:
    """A ReplicaSet is named after its Deployment and the hash of the revision, so it need not be asked for.

    A server on many nodes has a StatefulSet of its own for the workers of each leader. Only together they answer.
    """
    if name := (meta.get("labels") or {}).get(f"{_LWS}/name"):
        return "LeaderWorkerSet", name
    ref = next((r for r in meta.get("ownerReferences") or [] if r.get("controller")), None)
    if ref is None:
        return "Pod", meta["name"]
    suffix = f"-{(meta.get('labels') or {}).get('pod-template-hash')}"
    if ref["kind"] == "ReplicaSet" and ref["name"].endswith(suffix):
        return "Deployment", ref["name"].removesuffix(suffix)
    return ref["kind"], ref["name"]


def _trouble(pod: dict, now: datetime) -> tuple[str, str] | None:
    """What keeps a pod from answering, and what Kubernetes says about it."""
    status = pod["status"]
    conditions = _conditions(status)
    placed, ready = conditions.get("PodScheduled", {}), conditions.get("Ready", {})
    if not pod["spec"].get("nodeName"):
        return ("waiting", placed.get("message") or "") if placed.get("reason") == "Unschedulable" else None
    for container in [*(status.get("initContainerStatuses") or []), *(status.get("containerStatuses") or [])]:
        waiting = (container.get("state") or {}).get("waiting") or {}
        if kind := _REASONS.get(waiting.get("reason")):
            return kind, waiting.get("message") or waiting["reason"]
    times = [t for c in (placed, ready) if (t := c.get("lastTransitionTime"))]
    if ready.get("status") != "True" and times and now - datetime.fromisoformat(max(times)) > _TOO_LONG:
        return "slow", ready.get("message") or ""
    return None


class _Reader:
    def __init__(self, naming: GpuNaming, now: datetime, turn: asyncio.Lock):
        self.naming, self.now, self.turn, self.gate = naming, now, turn, asyncio.Semaphore(_PAGES)
        self.uids: list[str] = []
        self.type_of_node: dict[tuple[str, str], str | None] = {}  # by node and resource
        self.nodes: list[tuple[str, str, int, bool]] = []  # name, resource, GPUs, takes new pods
        self.held: dict[tuple[str, str], int] = defaultdict(int)  # by node and resource
        self.workloads: dict[tuple[str, str, str], dict] = {}
        self.pods: dict[tuple[str, str], Pod] = {}  # by namespace and name

    async def pages(self, ask, *args, take, **query) -> None:
        """Hand each item of a list to ``take``. Only a page that is in memory keeps a place in the gate."""
        more = None
        while True:
            page = {"limit": PAGE} | ({"_continue": more} if more else {})
            response = await ask(*args, _preload_content=False, _request_timeout=_ANSWER, **page, **query)
            async with response:
                if response.status != 200:
                    raise ApiException(status=response.status, reason=response.reason)
                async with self.gate:
                    body = await response.read()
                    async with self.turn:
                        page = json.loads(body)
                        for item in page.get("items") or []:
                            take(item)
                        more = (page.get("metadata") or {}).get("continue")
                        del body, page
                        await asyncio.sleep(0)  # so that pages that came together do not hold up the other jobs
            if not more:
                return

    def take_node(self, node: dict) -> None:
        meta, status = node["metadata"], node.get("status") or {}
        self.uids.append(meta["uid"])
        usable = _is_ready(status) and not (node.get("spec") or {}).get("unschedulable")
        for resource in self.naming.resources:
            self.type_of_node[meta["name"], resource] = self.naming.type_of(meta.get("labels") or {}, resource)
            if gpus := _quantity_int((status.get("allocatable") or {}).get(resource)):
                self.nodes.append((meta["name"], resource, gpus, usable))

    def workload(self, ns: str, kind: str, name: str) -> dict:
        return self.workloads.setdefault((ns, kind, name), {
            "ns": ns, "kind": kind, "name": name, "engine": None, "labels": [], "desired": None, "pods": 0,
            "ready": 0, "per_pod": 0, "gpus": {}, "waiting": {}, "troubles": {},
        })

    def _describe(self, of: dict, labels: dict, spec: dict) -> dict[str, int]:
        """What pods of one owner have in common. A job that runs an engine serves nobody."""
        labels = shared_labels(labels)
        if labels not in of["labels"]:
            of["labels"].append(labels)
        if of["kind"] != "Job" and not of["engine"]:
            detected = _detect_engine(spec.get("containers") or [])
            of["engine"] = detected and detected[0]
        gpus = {r: n for r in self.naming.resources if (n := _gpus(spec, r))}
        of["per_pod"] = max(of["per_pod"], sum(gpus.values()))
        return gpus

    def take_pod(self, pod: dict) -> None:
        meta, spec, status = pod["metadata"], pod["spec"], pod["status"]
        if status.get("phase") in _ENDED:
            return
        labels = meta.get("labels") or {}
        of = self.workload(meta["namespace"], *_owner(meta))
        gpus = self._describe(of, labels, spec)
        node = spec.get("nodeName")
        held = {}
        for resource, n in gpus.items() if node else ():  # a pod that ends holds its GPUs until it is gone
            key = pool_key(self.type_of_node.get((node, resource)), resource)
            held[key] = held.get(key, 0) + n
            of["gpus"][key] = of["gpus"].get(key, 0) + n
            self.held[node, resource] += n
        if held or node and of["engine"]:
            owner = of["ns"], of["kind"], of["name"]
            self.pods[meta["namespace"], meta["name"]] = Pod(
                owner, held, labels.get(f"{_LWS}/worker-index", "0") == "0")
        if meta.get("deletionTimestamp"):
            return
        of["pods"] += 1
        of["ready"] += _is_ready(status)
        if not (trouble := _trouble(pod, self.now)):
            return
        kind, message = trouble
        seen = of["troubles"].setdefault(kind, {"count": 0, "pods": []})
        seen["count"] += 1
        if len(seen["pods"]) < _SHOWN:
            seen["pods"].append({"name": meta["name"], "message": message[:_MESSAGE]})
        for resource in gpus if kind == "waiting" else ():
            key = pool_key(self.naming.type_of(spec.get("nodeSelector") or {}, resource), resource)
            of["waiting"][key] = of["waiting"].get(key, 0) + 1

    def take_deployment(self, deployment: dict) -> None:
        meta, spec = deployment["metadata"], deployment["spec"]
        template = spec["template"]
        of = self.workload(meta["namespace"], "Deployment", meta["name"])
        of["desired"] = spec.get("replicas", 1)
        self._describe(of, (template.get("metadata") or {}).get("labels") or {}, template["spec"])

    def pools(self, partial: bool) -> list[dict]:
        found: dict[tuple, dict] = {}
        for name, resource, gpus, usable in self.nodes:
            type_ = self.type_of_node[name, resource]
            of = found.setdefault((type_, resource), {
                "type": type_, "resource": resource,
                "total": 0, "free": 0, "most_free": 0, "unusable": 0,
            })
            left = max(0, gpus - self.held[name, resource])
            of["total"] += gpus
            if usable:
                of["free"] += left
                of["most_free"] = max(of["most_free"], left)
            else:
                of["unusable"] += left
        if partial:  # somebody else may hold them
            for of in found.values():
                of |= {"free": None, "most_free": None, "unusable": None}
        return [found[key] for key in sorted(found, key=lambda k: (k[0] is None, k[0] or "", k[1]))]


def _forbidden(exc: Exception) -> bool:
    return isinstance(exc, ApiException) and exc.status == 403


async def read_cluster(
    k8s: K8sClient, namespaces: set[str], naming: GpuNaming, now: datetime, turn: asyncio.Lock
) -> tuple[dict, dict[tuple[str, str], Pod]]:
    """What the board keeps of a cluster, and its pods that may be busy, by namespace and name.

    ``namespaces`` are those the portal knows. ``turn`` is shared by all clusters that are read at the time.
    """
    reader = _Reader(naming, now, turn)
    partial = False
    at_once = asyncio.Semaphore(_ASKED_AT_ONCE)
    unavailable: dict[str, list[str]] = defaultdict(list)
    routes: dict[str, dict] = {}

    async with await k8s._api_client() as api:
        host = api.configuration.host
        core, net, apps = client.CoreV1Api(api), client.NetworkingV1Api(api), client.AppsV1Api(api)

        async def of_namespace(kind: str, ask, ns: str, take, **query) -> None:
            """The others are worth showing without this one."""
            try:
                async with at_once:
                    await reader.pages(ask, ns, take=take, **query)
            except Exception as exc:
                unavailable[ns].append(kind)
                logger.info("Cannot list %s in %s (%s)", kind, ns, type(exc).__name__)

        try:
            await reader.pages(core.list_node, take=reader.take_node)
        except ApiException as exc:
            if not _forbidden(exc):
                raise
            partial = True
        try:
            await reader.pages(core.list_pod_for_all_namespaces, take=reader.take_pod, field_selector=_ACTIVE)
        except ApiException as exc:
            if not _forbidden(exc):
                raise
            partial = True
            list_pods = core.list_namespaced_pod
            await asyncio.gather(*(
                of_namespace("Pod", list_pods, ns, reader.take_pod, field_selector=_ACTIVE) for ns in namespaces
            ))

        # A server in a namespace the portal does not know would look as if nobody could call it.
        looked = namespaces | {w["ns"] for w in reader.workloads.values() if w["engine"]}

        def take_service(ns: str):
            return lambda s: routes[ns]["services"].update({s["metadata"]["name"]: s["spec"].get("selector") or {}})

        def take_ingress(ns: str):
            def take(ingress: dict) -> None:
                for rule in ingress["spec"].get("rules") or []:
                    for path in (rule.get("http") or {}).get("paths") or []:
                        if service := path["backend"].get("service"):
                            routes[ns]["paths"].append([
                                ingress["metadata"]["name"], (rule.get("host") or "").lower(), path.get("path") or "/",
                                path.get("pathType"), service["name"],
                            ])
            return take

        lists = []
        for ns in sorted(looked):
            routes[ns] = {"paths": [], "services": {}}
            lists += [
                of_namespace("Deployment", apps.list_namespaced_deployment, ns, reader.take_deployment),
                of_namespace("Ingress", net.list_namespaced_ingress, ns, take_ingress(ns)),
                of_namespace("Service", core.list_namespaced_service, ns, take_service(ns)),
            ]
        await asyncio.gather(*lists)

    kept = [w for w in reader.workloads.values() if w["gpus"] or w["waiting"] or w["engine"] or w["ns"] in looked]
    for workload in kept:
        if workload["desired"] is None:
            workload["desired"] = workload["pods"]
    return {
        "uids": [*reader.uids, host],  # what a cluster is known again by
        "partial": partial,
        "pools": reader.pools(partial),
        "namespaces": {ns: found | {"unavailable": sorted(unavailable[ns])} for ns, found in routes.items()},
        "workloads": kept,
    }, reader.pods

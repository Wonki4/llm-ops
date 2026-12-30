"""What the board keeps of one cluster: its GPUs, who holds them, what is wrong, and how its servers are reached."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from kubernetes_asyncio.client.exceptions import ApiException

from app.services.board_cluster import GpuNaming, Pod, read_cluster
from tests.played_cluster import GPU, PlayedCluster, _container

NOW = datetime(2026, 12, 30, 12, tzinfo=UTC)
H200 = f"H200|{GPU}"
NAMING = GpuNaming("gpu-type", (), (GPU,))


def ago(**time):
    return (NOW - timedelta(**time)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
async def cluster():
    async with PlayedCluster().running() as played:
        yield played


async def read(cluster, *namespaces, naming=NAMING):
    return (await read_cluster(cluster.client(), set(namespaces), naming, NOW, asyncio.Lock()))[0]


async def pods_of(cluster, *namespaces):
    return (await read_cluster(cluster.client(), set(namespaces), NAMING, NOW, asyncio.Lock()))[1]


def workload(data, name):
    return next(w for w in data["workloads"] if w["name"] == name)


def pool(type_="H200", resource=GPU, **counts):
    return {"type": type_, "resource": resource} | counts


# ─── GPUs ───────────────────────────────────────────────────


async def test_gpus_are_counted_per_type_with_what_one_node_still_has(cluster):
    for name in "abc":
        cluster.node(name)
    cluster.node("d", 4, label="A100")
    cluster.node("cpu", 0, label=None)
    cluster.serve("glm", nodes=["a", "b"], gpus=6)
    cluster.pod("ended", node="c", gpus=8, phase="Succeeded")
    cluster.pod("ending", node="c", gpus=3, ending=True)
    cluster.pod("waits", gpus=8, reason="Unschedulable")
    data = await read(cluster)
    assert data["pools"] == [
        pool("A100", total=4, free=4, most_free=4, unusable=0),
        pool(total=24, free=9, most_free=5, unusable=0),
    ]
    assert workload(data, "glm")["gpus"] == {H200: 12}
    assert workload(data, "ending")["gpus"] == {H200: 3}
    assert not data["partial"] and len(data["uids"]) == 6


async def test_what_is_left_on_a_closed_or_broken_node_cannot_be_used(cluster):
    cluster.node("open")
    cluster.node("closed", cordoned=True)
    cluster.node("broken", ready=False)
    cluster.serve("glm", nodes=["open", "closed"], gpus=2)
    data = await read(cluster)
    assert data["pools"] == [pool(total=24, free=6, most_free=6, unusable=14)]


async def test_a_type_has_the_name_of_its_profile_and_other_resources_are_apart(cluster):
    mig = "nvidia.com/mig-1g.5gb"
    naming = GpuNaming("gpu", (("gpu", "nv-h200", GPU, "H200"), ("zone", "z1", GPU, "Z")), (GPU, mig))
    cluster.node("a", label=None, gpu="nv-h200")
    cluster.node("b", label=None, gpu="raw-value")
    cluster.node("c", label=None, zone="z1")
    cluster.node("d", label=None)
    cluster.node("e", 7, resource=mig, label=None, gpu="nv-h200")
    cluster.pod("small", node="e", gpus=1, resource=mig)
    data = await read(cluster, naming=naming)
    assert [(p["type"], p["resource"], p["total"], p["free"]) for p in data["pools"]] == [
        ("H200", GPU, 8, 8), ("H200", mig, 7, 6), ("Z", GPU, 8, 8), ("raw-value", GPU, 8, 8), (None, GPU, 8, 8),
    ]


async def test_profiles_of_one_label_differ_by_their_resource(cluster):
    mig = "nvidia.com/mig-1g.5gb"
    profiles = (("gpu-type", "H200", mig, "H200 MIG"), ("gpu-type", "H200", GPU, "H200 whole"))
    naming = GpuNaming("gpu-type", profiles, (GPU, mig))
    cluster.node("a")
    cluster.node("b", 7, resource=mig)
    cluster.serve("glm", nodes=["a"], gpus=8)
    cluster.pod("waits", gpus=1, resource=mig, reason="Unschedulable", selector={"gpu-type": "H200"})
    data = await read(cluster, naming=naming)
    assert [(p["type"], p["resource"]) for p in data["pools"]] == [("H200 MIG", mig), ("H200 whole", GPU)]
    assert workload(data, "glm")["gpus"] == {f"H200 whole|{GPU}": 8}
    assert workload(data, "waits")["waiting"] == {f"H200 MIG|{mig}": 1}


async def test_a_pod_holds_the_most_that_its_containers_need_at_once(cluster):
    cluster.node("a")
    cluster.pod("init", node="a", gpus=1, init=[_container("prepare", 3)])
    cluster.pod("sidecar", node="a", gpus=1, init=[_container("proxy", 1, restartPolicy="Always")])
    data = await read(cluster)
    assert workload(data, "init")["gpus"] == {H200: 3}
    assert workload(data, "sidecar")["gpus"] == {H200: 2}


async def test_the_pods_that_may_be_busy_are_told_with_what_they_hold(cluster):
    lws = "leaderworkerset.sigs.k8s.io"
    cluster.node("a")
    cluster.node("b", label="A100")
    cluster.serve("glm", nodes=["a", "b"], gpus=2)
    cluster.serve("tiny", nodes=["a"], gpus=0)
    cluster.pod("web", node="a")
    cluster.pod("waits", gpus=8, reason="Unschedulable")
    cluster.pod("ended", node="a", gpus=1, phase="Succeeded")
    for n in range(2):
        labels = {f"{lws}/name": "big", f"{lws}/worker-index": str(n)}
        cluster.pod(f"big-0-{n}", node="a", gpus=1, labels=labels, image="vllm/vllm-openai:v1")
    a100 = f"A100|{GPU}"
    glm, tiny, big = [("serving", *of) for of in (
        ("Deployment", "glm"), ("Deployment", "tiny"), ("LeaderWorkerSet", "big"))]
    assert {name: pod for (_, name), pod in (await pods_of(cluster, "serving")).items()} == {
        "glm-5d9c-0": Pod(glm, {H200: 2}, True), "glm-5d9c-1": Pod(glm, {a100: 2}, True),
        "tiny-5d9c-0": Pod(tiny, {}, True),
        "big-0-0": Pod(big, {H200: 1}, True), "big-0-1": Pod(big, {H200: 1}, False),
    }


# ─── Deployments ────────────────────────────────────────────


async def test_pods_are_kept_as_their_deployment(cluster):
    cluster.node("a", 64)
    cluster.serve("glm", nodes=["a"] * 3, gpus=2, labels={"app": "glm", "llm-d.ai/role": "decode"})
    cluster.pod("glm-new", node="a", gpus=2, ready=False, since=ago(minutes=5), placed=ago(minutes=5),
                labels={"app": "glm", "v": "2", "pod-template-hash": "77aa"}, owner=("Deployment", "glm"),
                image="vllm/vllm-openai:v2")
    cluster.pod("glm-old", node="a", gpus=2, labels={"app": "glm"}, owner=("Deployment", "glm"), ending=True)
    data = await read(cluster)
    assert workload(data, "glm") == {
        "ns": "serving", "kind": "Deployment", "name": "glm", "engine": "vllm",
        "labels": [{"app": "glm", "llm-d.ai/role": "decode"}, {"app": "glm", "v": "2"}, {"app": "glm"}],
        "desired": 3, "pods": 4, "ready": 3, "per_pod": 2, "gpus": {H200: 10}, "waiting": {}, "troubles": {},
    }


async def test_a_deployment_without_pods_is_known_with_the_labels_of_its_next_ones(cluster):
    cluster.deployment("asleep", replicas=0, labels={"app": "asleep"}, image="sglang:v1", gpus=4)
    data = await read(cluster, "serving")
    assert workload(data, "asleep") == {
        "ns": "serving", "kind": "Deployment", "name": "asleep", "engine": "sglang", "labels": [{"app": "asleep"}],
        "desired": 0, "pods": 0, "ready": 0, "per_pod": 4, "gpus": {}, "waiting": {}, "troubles": {},
    }


async def test_other_owners_keep_their_name_and_a_job_is_no_server(cluster):
    cluster.node("a", 64)
    for n in range(2):
        own = {"app": "set", "statefulset.kubernetes.io/pod-name": f"set-{n}", "apps.kubernetes.io/pod-index": str(n)}
        cluster.pod(f"set-{n}", node="a", gpus=1, labels=own, owner=("StatefulSet", "set"), image="vllm:1")
    cluster.pod("batch-x", node="a", gpus=1, owner=("Job", "batch"), image="vllm:1", labels={"job-name": "batch"})
    cluster.pod("alone", node="a", gpus=1)
    data = await read(cluster)
    kept = {w["name"]: (w["kind"], w["engine"], w["labels"], w["desired"]) for w in data["workloads"]}
    assert kept == {
        "set": ("StatefulSet", "vllm", [{"app": "set"}], 2),
        "batch": ("Job", None, [{}], 1),
        "alone": ("Pod", None, [{}], 1),
    }


async def test_the_leader_and_the_workers_of_a_server_on_many_nodes_are_one(cluster):
    cluster.node("a", 64)
    lws = "leaderworkerset.sigs.k8s.io"
    for group in "01":
        for n, (pod, owner) in enumerate(((f"ds-{group}", "ds"), (f"ds-{group}-1", f"ds-{group}"))):
            own = {f"{lws}/name": "ds", f"{lws}/group-index": group, f"{lws}/worker-index": str(n), "app": "ds"}
            cluster.pod(pod, node="a", gpus=8, labels=own, owner=("StatefulSet", owner), image="vllm:1")
    data = await read(cluster)
    server, = data["workloads"]
    assert (server["name"], server["kind"], server["ready"], server["desired"]) == ("ds", "LeaderWorkerSet", 4, 4)
    assert server["gpus"] == {H200: 32} and server["labels"] == [{f"{lws}/name": "ds", "app": "ds"}]


async def test_only_what_the_board_can_need_is_kept(cluster):
    cluster.node("a")
    cluster.pod("web", "shop", node="a")
    cluster.pod("gpu", "lab", node="a", gpus=1)
    cluster.pod("proxy", "known", node="a")
    cluster.serve("glm", "models", nodes=["a"], gpus=1)
    cluster.pod("router", "models", node="a")
    data = await read(cluster, "known")
    assert {w["name"] for w in data["workloads"]} == {"gpu", "proxy", "glm", "router"}


# ─── What is wrong ──────────────────────────────────────────


async def test_each_trouble_is_counted_with_what_kubernetes_said(cluster):
    cluster.node("a", 64)
    of = {"owner": ("Deployment", "glm"), "image": "vllm:1", "gpus": 1}
    for n in range(7):
        cluster.pod(f"waits-{n}", **of, reason="Unschedulable", message="0/3 nodes are available", selector={
            "gpu-type": "H200"})
    cluster.pod("crash", node="a", ready=False, reason="CrashLoopBackOff", message="back-off 5m0s", **of)
    cluster.pod("pull", node="a", ready=False, reason="ImagePullBackOff", message="x" * 900, **of)
    cluster.pod("pull-2", node="a", ready=False, reason="ErrImagePull", **of)
    cluster.pod("slow", node="a", ready=False, since=ago(minutes=31), placed=ago(minutes=40), **of)
    cluster.pod("gated", reason="SchedulingGated", **of)
    glm = workload(await read(cluster), "glm")
    assert {kind: t["count"] for kind, t in glm["troubles"].items()} == {
        "waiting": 7, "crash": 1, "image": 2, "slow": 1}
    assert glm["troubles"]["waiting"]["pods"][0] == {"name": "waits-0", "message": "0/3 nodes are available"}
    assert len(glm["troubles"]["waiting"]["pods"]) == 5
    assert len(glm["troubles"]["image"]["pods"][0]["message"]) <= 400
    assert glm["waiting"] == {H200: 7} and glm["ready"] == 0


async def test_getting_ready_counts_from_the_later_of_the_two_times(cluster):
    cluster.node("a", 64)
    of = {"node": "a", "ready": False, "gpus": 1}
    cluster.pod("just-placed", since=ago(hours=5), placed=ago(minutes=3), **of)
    cluster.pod("ran-for-days", since=ago(minutes=1), placed=ago(days=9), **of)
    cluster.pod("too-long", since=ago(minutes=45), placed=ago(minutes=50), **of)
    cluster.pod("on-its-way-out", since=ago(hours=9), placed=ago(hours=9), ending=True, **of)
    data = await read(cluster)
    assert [w["name"] for w in data["workloads"] if w["troubles"]] == ["too-long"]


async def test_a_waiting_pod_that_names_no_type_has_none(cluster):
    cluster.node("a")
    cluster.pod("waits", gpus=8, reason="Unschedulable")
    assert workload(await read(cluster), "waits")["waiting"] == {f"|{GPU}": 1}


# ─── How servers are reached ────────────────────────────────


async def test_routes_are_read_where_the_portal_looks_and_where_servers_run(cluster):
    cluster.node("a")
    cluster.serve("glm", "models", nodes=["a"])
    cluster.service("glm", "models", {"app": "glm"})
    cluster.ingress("front", "GLM.test", "glm", "models", "/v1")
    cluster.service("shop", "shop", {"app": "shop"})
    data = await read(cluster, "known")
    assert data["namespaces"] == {
        "known": {"paths": [], "services": {}, "unavailable": []},
        "models": {
            "paths": [["front", "glm.test", "/v1", "Prefix", "glm"]], "services": {"glm": {"app": "glm"}},
            "unavailable": [],
        },
    }


# ─── Large, slow and forbidden ──────────────────────────────


async def test_pods_come_in_pages(cluster):
    cluster.node("a", 5000)
    for n in range(1203):
        cluster.pod(f"p-{n}", node="a", gpus=1, owner=("ReplicaSet", "many"))
    data = await read(cluster)
    assert workload(data, "many")["gpus"] == {H200: 1203}
    pages = [(query["limit"], query.get("continue")) for kind, _, query in cluster.asked if kind == "pods"]
    assert pages == [("200", None), *(("200", str(n)) for n in range(200, 1201, 200))]


async def test_without_the_right_to_see_everything_the_known_namespaces_are_read(cluster):
    cluster.node("a")
    cluster.serve("glm", "known", nodes=["a"], gpus=2)
    cluster.serve("other", "secret", nodes=["a"], gpus=2)
    cluster.denied = {"pods"}
    data = await read(cluster, "known")
    assert data["partial"]
    assert [w["name"] for w in data["workloads"]] == ["glm"]
    assert data["pools"] == [pool(total=8, free=None, most_free=None, unusable=None)]


async def test_without_the_right_to_see_nodes_the_types_are_not_known(cluster):
    cluster.node("a")
    cluster.serve("glm", nodes=["a"], gpus=2)
    cluster.denied = {"nodes"}
    data = await read(cluster)
    assert data["partial"] and data["pools"] == []
    assert workload(data, "glm")["gpus"] == {f"|{GPU}": 2}


async def test_what_one_namespace_does_not_tell_is_noted(cluster):
    cluster.service("glm", "known", {"app": "glm"})
    cluster.denied = {"ingresses/known"}
    cluster.broken = {"deployments/known": 500}
    data = await read(cluster, "known")
    assert data["namespaces"]["known"]["services"] == {"glm": {"app": "glm"}}
    assert data["namespaces"]["known"]["unavailable"] == ["Deployment", "Ingress"]


async def test_any_other_answer_fails_the_whole_read(cluster):
    cluster.node("a")
    for kind, status in (("pods", 500), ("nodes", 401)):
        cluster.broken = {kind: status}
        with pytest.raises(ApiException) as failed:
            await read(cluster)
        assert failed.value.status == status


async def test_a_reading_names_its_api_server(cluster):
    """So that a cluster is known again by an account that may not list nodes."""
    cluster.node("a", uid="n1")
    assert (await read(cluster))["uids"] == ["n1", cluster.url]
    cluster.denied = {"nodes"}
    assert (await read(cluster))["uids"] == [cluster.url]

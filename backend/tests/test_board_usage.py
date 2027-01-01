"""How busy the pods of a cluster are: which numbers count, whose they are, and what is not known."""

import gzip
import re

import pytest

from app.services.board_cluster import Pod
from app.services.board_usage import UsageError, read_usage
from app.services.cluster_prometheus import PrometheusConnection
from tests.played_cluster import GPU
from tests.played_prometheus import PlayedPrometheus, vector

H200, A100 = f"H200|{GPU}", f"A100|{GPU}"
URL = "http://prometheus.example"


class Place:
    """A cluster with its pods and its Prometheus."""

    def __init__(self):
        self.prometheus, self.pods, self.engines = PlayedPrometheus(), {}, {}

    def pod(self, name, of=None, *, ns="serving", gpus=8, pool=H200, engine="vllm", serves=True):
        owner = (ns, "Deployment", of or name.rpartition("-")[0])
        self.pods[ns, name] = Pod(owner, {pool: gpus} if gpus else {}, serves)
        self.engines[owner] = engine

    async def read(self, **connection):
        conn = PrometheusConnection(**dict(url=URL, shared=False, label_name=None, label_value=None) | connection)
        async with self.prometheus.client() as http:
            return await read_usage(http, conn, self.pods, self.engines)


@pytest.fixture
def place():
    return Place()


# ─── GPUs ───────────────────────────────────────────────────


async def test_the_gpus_of_a_deployment_are_as_busy_as_their_average(place):
    place.pod("glm-0", gpus=8)
    place.pod("glm-1", gpus=8)
    place.pod("glm-2", gpus=8, pool=A100)
    place.prometheus.gpus("glm-0", 0.9)
    place.prometheus.gpus("glm-1", 0.2)
    place.prometheus.gpus("glm-2", 0.5)
    glm = (await place.read())["serving/Deployment/glm"]
    assert glm["util"] == {H200: [0.55, 16], A100: [0.5, 8]}
    assert glm["busiest"] == {H200: 0.9, A100: 0.5}
    assert glm["util_read"]


async def test_each_gpu_of_a_pod_counts(place):
    """The average of a pod hides that somebody works with one of its GPUs."""
    place.pod("lab-0", engine=None)
    place.prometheus.gpus("lab-0", [0, 0.4, 0, 0, 0, 0, 0, 0])
    lab = (await place.read())["serving/Deployment/lab"]
    assert lab["util"] == {H200: [0.05, 8]} and lab["busiest"] == {H200: 0.4} and lab["util_read"]


async def test_a_pod_of_which_only_some_gpus_are_told_is_not_known(place):
    place.pod("some-0")
    place.pod("moved-0")
    place.prometheus.gpus("some-0", [0.5, 0.7])
    place.prometheus.gpus("moved-0", [0.2] * 10)  # started again under its name, on other GPUs
    read = await place.read()
    some, moved = read["serving/Deployment/some"], read["serving/Deployment/moved"]
    assert some["util"] == {H200: [0.6, 2]} and not some["util_read"]
    assert moved["util"] == {H200: [0.2, 8]} and moved["util_read"]


async def test_of_the_two_measures_the_higher_one_counts(place):
    """MIG has only the second one. An exporter that cannot tell whose the work is writes 0 as the first one."""
    for name in ("mig-0", "zero-0", "whole-0", "shared-0"):
        place.pod(name)
    place.prometheus.gpus("mig-0", 0.4, kind="gr")
    for kind, value in (("dev", 0), ("gr", 0.7)):
        place.prometheus.gpus("zero-0", value, kind=kind)
    for kind, value in (("dev", 0.8), ("gr", 0.6)):
        place.prometheus.gpus("whole-0", value, kind=kind)
    place.prometheus.gpus("shared-0", 1.7)
    place.pod("mixed-0", gpus=2)
    place.prometheus.gpus("mixed-0", [0.8, 0])
    place.prometheus.gpus("mixed-0", [0.1, 0.6], kind="gr")
    read = await place.read()
    assert {key.rpartition("/")[2]: of["busiest"][H200] for key, of in read.items()} == {
        "mig": 0.4, "zero": 0.7, "whole": 0.8, "shared": 1, "mixed": 0.8,
    }
    assert read["serving/Deployment/mixed"]["util"] == {H200: [0.7, 2]}


async def test_only_pods_that_hold_gpus_are_busy_with_them(place):
    """The line of a GPU that nobody holds has the name of the exporter itself."""
    place.pod("exporter-x", of="exporter", ns="gpu-operator", gpus=0, engine=None)
    place.pod("glm-0")
    place.prometheus.gpus("exporter-x", 0.9, ns="gpu-operator", exported=False)
    place.prometheus.gpus("glm-0", 0.3, exported=False)  # this Prometheus keeps the labels of the exporter
    place.prometheus.gpus("elsewhere-0", 0.9)
    read = await place.read()
    assert read["gpu-operator/Deployment/exporter"]["util"] == {}
    assert read["serving/Deployment/glm"]["util"] == {H200: [0.3, 8]}
    assert "serving/Deployment/elsewhere" not in read


async def test_what_is_not_known_is_told_apart_from_nothing(place):
    place.pod("half-0")
    place.pod("half-1")
    place.pod("dark-0")
    place.prometheus.gpus("half-0", 0.5)
    place.prometheus.gpus("dark-0", float("nan"))
    read = await place.read()
    half, dark = read["serving/Deployment/half"], read["serving/Deployment/dark"]
    assert half["util"] == {H200: [0.5, 8]} and not half["util_read"]
    assert dark["util"] == {} and not dark["util_read"] and not dark["engine_read"] and not dark["asked"]
    assert [dark[k] for k in ("kv", "running", "waiting", "rpm")] == [None] * 4


# ─── Engines ────────────────────────────────────────────────


async def test_requests_are_added_up_and_of_the_cache_the_fullest_counts(place):
    place.pod("glm-0")
    place.pod("glm-1")
    place.prometheus.says("glm-0", running=10.5, capacity=2, kv=0.9, rpm=100)
    place.prometheus.says("glm-1", running=20, capacity=0, kv=0.4, rpm=50.5)
    glm = (await place.read())["serving/Deployment/glm"]
    assert {k: glm[k] for k in ("running", "waiting", "kv", "rpm")} == {
        "running": 30.5, "waiting": 2, "kv": 0.9, "rpm": 150.5,
    }
    assert glm["engine_read"] and glm["asked"]


async def test_a_server_on_many_nodes_has_its_numbers_from_the_leader(place):
    place.pod("big-0")
    place.pod("big-0-1", of="big", serves=False)
    place.prometheus.says("big-0", running=0, kv=0, rpm=0)
    big = (await place.read())["serving/Deployment/big"]
    assert big["engine_read"] and not big["util_read"] and not big["asked"]


async def test_one_silent_pod_leaves_the_requests_unknown(place):
    place.pod("glm-0")
    place.pod("glm-1")
    place.pod("train-0", engine=None)
    place.prometheus.says("glm-0", running=0, rpm=0)
    read = await place.read()
    assert not read["serving/Deployment/glm"]["engine_read"]
    assert not read["serving/Deployment/train"]["engine_read"]


@pytest.mark.parametrize("said", [dict(rpm=0.2), dict(running=1), dict(capacity=1), dict(appeared=3)])
async def test_any_sign_of_a_request_is_one(place, said):
    """A counter that was not there before does not say when its requests came. So it is no rate."""
    place.pod("glm-0")
    place.prometheus.says("glm-0", **dict(running=0, rpm=0) | said)
    glm = (await place.read())["serving/Deployment/glm"]
    assert glm["asked"] and glm["rpm"] == said.get("rpm", 0)


async def test_requests_are_held_up_when_they_wait_for_room_all_the_time(place):
    """vLLM also counts those that wait for a cache from elsewhere, and only the newer one tells them apart."""
    for name, engine, said in (
        ("room", "vllm", dict(capacity=3, waiting=9, stuck_capacity=1, stuck_waiting=5, kv=0.4)),
        ("fetch", "vllm", dict(capacity=0, waiting=9, stuck_waiting=5, kv=0.99)),
        ("old_full", "vllm", dict(waiting=9, stuck_waiting=5, kv=0.95)),
        ("old_free", "vllm", dict(waiting=9, stuck_waiting=5, kv=0.5)),
        ("queue", "sglang", dict(queue=4, stuck_queue=1, kv=0.3)),
        ("decode_full", "sglang", dict(queue=0, prealloc=6, stuck_prealloc=2, kv=0.97)),
        ("decode_free", "sglang", dict(queue=0, prealloc=6, stuck_prealloc=2, kv=0.6)),
        ("short", "sglang", dict(queue=4, kv=0.99)),
    ):
        place.pod(f"{name}-0", engine=engine)
        place.prometheus.says(f"{name}-0", running=1, **said)
    read = {key.rpartition("/")[2]: (of["waiting"], of["stuck"]) for key, of in (await place.read()).items()}
    assert read == {
        "room": (3, 1), "fetch": (0, 0), "old_full": (9, 1), "old_free": (9, 0),
        "queue": (4, 1), "decode_full": (6, 1), "decode_free": (0, 0), "short": (4, 0),
    }


# ─── The questions ──────────────────────────────────────────


async def test_one_of_many_clusters_is_asked_for_in_every_part_of_a_question(place):
    place.pod("glm-0")
    await place.read(shared=True, label_name="cluster", label_value='a"b', token="token-value")
    assert 4 <= len(place.prometheus.asked) <= 7
    for url, headers, query in place.prometheus.asked:
        assert url == f"{URL}/api/v1/query" and headers["authorization"] == "Bearer token-value"
        assert headers["accept-encoding"] == "identity"
        names = re.findall(r"(?:vllm|sglang):\w+|DCGM_\w+", query)
        assert len(names) == query.count('cluster="a\\"b"') > 0
        assert "glm" not in query
    assert len({query for _, _, query in place.prometheus.asked}) == len(place.prometheus.asked)
    # Only this one tells percent. The others are shares.
    asked = " ".join(query for _, _, query in place.prometheus.asked)
    assert re.findall(r"(DCGM_\w+)[^()]*\)\) / 100", asked) == ["DCGM_FI_DEV_GPU_UTIL"] and asked.count("/ 100") == 1


@pytest.mark.parametrize("names", [("kubernetes_namespace", "kubernetes_pod_name"), ("namespace", "pod_name")])
async def test_engines_have_the_label_names_of_their_prometheus_and_gpus_their_own(place, names):
    """An exporter of GPUs tells the pod itself. How its cluster is scraped does not change that name."""
    place.pod("glm-0")
    place.prometheus.gpus("glm-0", 0.4)
    place.prometheus.values["running"].append(
        ({"namespace": "serving", "pod": "collector-0"} | dict(zip(names, ("serving", "glm-0"))), 3)
    )
    glm = (await place.read(pod_labels=names))["serving/Deployment/glm"]
    assert glm["running"] == 3 and glm["util"] == {H200: [0.4, 8]}
    for _, _, query in place.prometheus.asked:
        if "DCGM" in query:
            assert "by (namespace, pod, exported_namespace, exported_pod, gpu" in query
        else:
            assert f"by ({names[0]}, {names[1]}" in query and "by (namespace, pod)" not in query


@pytest.mark.parametrize("status, headers, body, code", [
    (503, {}, b"secret-value", "HTTP 503"),
    (302, {"location": "http://elsewhere"}, b"", "HTTP 302"),
    (200, {}, b"<html>secret-value", "unexpected answer"),
    (200, {}, b'{"status": "error", "error": "secret-value"}', "unexpected answer"),
    (200, {}, vector([{"metric": {}}]), "unexpected answer"),
    (200, {}, b"x" * (8 * 1024 * 1024 + 1), "answer too large"),
    # Nobody asked for something packed, and it may be much larger than it looks.
    (200, {"content-encoding": "gzip"}, gzip.compress(vector([])), "unexpected answer"),
])
async def test_an_answer_that_is_none_is_told_without_its_text(place, status, headers, body, code):
    place.pod("glm-0")
    place.prometheus.answer = status, headers, body
    with pytest.raises(UsageError) as told:
        await place.read()
    assert str(told.value) == code

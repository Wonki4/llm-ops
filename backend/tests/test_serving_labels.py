"""Which labels the metrics of the engines carry: what the connection test tells, and when the live metrics say so."""

import gzip
import json
from urllib.parse import parse_qs

import httpx
import pytest

from app.services import serving_labels
from app.services.cluster_prometheus import PrometheusConnection
from app.services.serving_labels import labels_differ, probe_prometheus

TTFT, E2E = "time_to_first_token_seconds_count", "e2e_request_latency_seconds_count"


def series(pod, ns="serving", names=("namespace", "pod"), prefix="vllm:", **more):
    """The labels of an engine's pod, as its two counters carry them."""
    own = dict(zip(names, (ns, pod))) | {"engine": "0", "model_name": "glm", "job": "serving"} | more
    return [{"__name__": prefix + metric} | own for metric in (TTFT, E2E)]


def connection(names=("namespace", "pod"), cluster=None):
    label = "cluster" if cluster else None
    return PrometheusConnection("http://prom/base", bool(cluster), label, cluster, "secret-token", names)


@pytest.fixture
def prometheus(monkeypatch):
    """Answers with ``rows``, or with ``answer``."""
    class Played:
        rows, answer, asked = [], None, []

        def __call__(self, request):
            self.asked.append(request)
            answer = self.answer or httpx.Response(200, json={"status": "success", "data": {
                "resultType": "vector", "result": [{"metric": labels, "value": [0, "1"]} for labels in self.rows],
            }})
            return httpx.Response(answer.status_code, headers=answer.headers, stream=answer.stream)  # not read yet

    played = Played()
    played.asked = []
    real = httpx.AsyncClient
    monkeypatch.setattr(
        serving_labels.httpx, "AsyncClient", lambda **options: real(transport=httpx.MockTransport(played), **options),
    )
    return played


def uses(told):
    return {label["use"]: (label["name"], label["example"]) for label in told["labels"] if label["use"]}


async def test_the_pods_found_by_the_names_in_use_are_counted(prometheus):
    prometheus.rows = series("glm-0") + series("glm-1") + series("glm-0", ns="other", prefix="sglang:")
    told = await probe_prometheus(connection())
    assert (told["ok"], told["state"], told["series_found"], told["pods"]) == (True, "found", True, 3)
    assert told["suggestion"] is None
    assert uses(told) == {"namespace": ("namespace", "serving"), "pod": ("pod", "glm-0")}


async def test_one_question_stays_within_the_cluster_and_keeps_the_token(prometheus):
    prometheus.rows = series("glm-0", cluster='a"b')
    told = await probe_prometheus(connection(cluster='a"b'))
    (request,) = prometheus.asked
    query = parse_qs(request.content.decode())["query"][0]
    assert request.url.path == "/base/api/v1/query" and request.headers["authorization"] == "Bearer secret-token"
    assert 'cluster="a\\"b"' in query and "secret-token" not in str(told)
    assert uses(told)["cluster"] == ("cluster", 'a"b')


@pytest.mark.parametrize("names", [
    ("kubernetes_namespace", "kubernetes_pod_name"),
    ("k8s_namespace_name", "k8s_pod_name"),
    ("namespace", "pod_name"),
])
async def test_other_names_are_found_and_offered(prometheus, names):
    prometheus.rows = series("glm-0", names=names) + series("glm-1", names=names)
    told = await probe_prometheus(connection())
    assert (told["ok"], told["state"], told["series_found"], told["pods"]) == (True, "other_labels", False, 0)
    assert told["suggestion"] == {"namespace": names[0], "pod": names[1], "pods": 2}
    assert uses(told) == {"namespace": (names[0], "serving"), "pod": (names[1], "glm-0")}
    used = await probe_prometheus(connection(names))
    assert (used["state"], used["pods"], used["suggestion"]) == ("found", 2, None)


@pytest.mark.parametrize("pods", [1, 3])
async def test_the_pod_of_a_collector_is_not_taken_for_an_engine(prometheus, pods):
    """namespace and pod are there, but tell who passed the metrics on."""
    prometheus.rows = [
        labels | {"namespace": "monitoring", "pod": "collector-0"}
        for n in range(pods) for labels in series(f"glm-{n}", names=("exported_namespace", "exported_pod"))
    ]
    told = await probe_prometheus(connection())
    assert (told["state"], told["pods"]) == ("better_labels", 1)
    assert told["suggestion"] == {"namespace": "exported_namespace", "pod": "exported_pod", "pods": pods}
    assert (await probe_prometheus(connection(("exported_namespace", "exported_pod"))))["state"] == "found"


async def test_two_names_for_the_same_pods_need_no_change(prometheus):
    """Something in the pod itself passes the metrics on, so that the collector is the same pod."""
    passed_on = {"exported_namespace": "serving", "exported_pod": "glm-0"}
    prometheus.rows = [labels | passed_on for labels in series("glm-0")]
    told = await probe_prometheus(connection())
    assert (told["state"], told["suggestion"]) == ("found", None)


async def test_names_of_their_own_are_not_talked_out_of(prometheus):
    """Somebody chose names that nobody else uses, and they find as many pods as the usual ones."""
    prometheus.rows = [labels | {"ns": "serving", "workload_pod": "glm-0"} for labels in series("glm-0")]
    told = await probe_prometheus(connection(("ns", "workload_pod")))
    assert (told["state"], told["suggestion"]) == ("found", None)


async def test_without_a_label_for_the_pod_all_labels_are_shown(prometheus):
    prometheus.rows = series("10.0.0.7:8000", names=("namespace", "instance"), prefix="vllm:", workload="glm-0")
    told = await probe_prometheus(connection())
    assert (told["state"], told["suggestion"]) == ("no_pod_label", None)
    assert {"name": "workload", "example": "glm-0", "use": None} in told["labels"]
    assert not {"__name__", "le"} & {label["name"] for label in told["labels"]}


async def test_metrics_with_another_spelling_are_told_apart_from_none(prometheus):
    prometheus.rows = series("glm-0", prefix="vllm_")
    assert (await probe_prometheus(connection()))["state"] == "renamed"
    prometheus.rows = []
    told = await probe_prometheus(connection())
    assert (told["ok"], told["state"], told["series_found"], told["labels"]) == (True, "none", False, [])


@pytest.mark.parametrize("answer", [
    httpx.Response(403), httpx.Response(200, text="<html>secret-value"), httpx.Response(302),
    httpx.Response(200, json={"status": "error", "error": "secret-value"}),
    httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": [{}]}}),
    httpx.Response(200, content=b"x" * (8 * 1024 * 1024 + 1)),
])
async def test_an_answer_that_is_none_is_told_without_its_text(prometheus, answer):
    prometheus.answer = answer
    told = await probe_prometheus(connection())
    assert (told["ok"], told["state"], told["series_found"]) == (False, "unreachable", None)
    assert "secret" not in str(told)


async def test_an_answer_is_never_unpacked(prometheus):
    """A small packed answer can hold any amount, so that the limit has to count what arrives."""
    body = json.dumps({"status": "success", "data": {"resultType": "vector", "result": []}}).encode()
    prometheus.answer = httpx.Response(200, content=gzip.compress(body), headers={"content-encoding": "gzip"})
    assert (await probe_prometheus(connection()))["state"] == "unreachable"
    (request,) = prometheus.asked
    assert request.headers["accept-encoding"] == "identity"


# ─── When nothing was found for a model ─────────────────────


USUAL = ("namespace", "pod")
POD = {("serving", "glm-0")}


@pytest.mark.parametrize(("rows", "names", "differ"), [
    ([], USUAL, False),  # no engine is scraped at all
    (series("other-0"), USUAL, False),  # others are, and this pod is not
    (series("glm-0", ns="elsewhere"), USUAL, False),  # a pod of the same name
    (series("glm-0", names=("kubernetes_namespace", "kubernetes_pod_name")), USUAL, True),
    (series("10.0.0.7:8000", names=("namespace", "instance")), USUAL, True),
    (series("other-0"), ("ns", "pod_name"), True),
    ([row | {"namespace": "monitoring", "pod": "collector-0"}
      for row in series("glm-0", names=("exported_namespace", "exported_pod"))], USUAL, True),
    (series("glm-0", prefix="vllm_"), USUAL, False),  # the labels are right, the metrics have another spelling
    (series("other-0") + series("glm-0", names=("namespace", "pod_name")), USUAL, True),
    (series("other-0") + series("glm-0", hostname="glm-0", prefix="sglang:"), USUAL, False),
])
def test_labels_differ_when_the_pod_is_there_under_another_name(rows, names, differ):
    assert labels_differ(rows, names, POD) is differ

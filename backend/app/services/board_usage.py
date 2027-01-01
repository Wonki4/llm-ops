"""How busy the pods of a cluster were in the last 5 minutes, added up per workload, for the model board.

The Prometheus of the cluster is asked for all pods at once, and its answers are matched with the pods that the worker
has just read. So a question needs no names, and nothing of what is not known becomes a zero.
"""

import asyncio
import json
import logging
import math
from collections import defaultdict

import httpx

from app.services.board_cluster import Pod
from app.services.cluster_prometheus import PrometheusConnection
from app.services.prometheus_latency import POD_LABELS

_PATH = "/api/v1/query"
_PATIENCE = 10  # seconds, for a question. The caller has as many for all of them
_ANSWER = 8 * 1024 * 1024  # bytes
_AT_ONCE = 3  # questions
_FULL = 0.9  # of the KV cache: what waits then waits for room, whatever else it may wait for
_GPU = "namespace, pod, exported_namespace, exported_pod, gpu, GPU_I_ID"  # or a part of one

_KV = ("vllm:kv_cache_usage_perc", "vllm:gpu_cache_usage_perc", "sglang:token_usage")
_FINISHED = ("vllm:e2e_request_latency_seconds_count", "sglang:e2e_request_latency_seconds_count")
# With priorities SGLang also tells each of them. The line without one is the total.
_WAITING = {
    "capacity": ("vllm:num_requests_waiting_by_reason", 'reason="capacity"'),
    "waiting": ("vllm:num_requests_waiting",),
    "queue": ("sglang:num_queue_reqs", 'priority=""'),
    "prealloc": ("sglang:num_decode_prealloc_queue_reqs", 'priority=""'),
}


def _tells_no_address(record: logging.LogRecord) -> bool:
    return _PATH not in record.getMessage()


# It writes every address that it asks into the log of the worker.
logging.getLogger("httpx").addFilter(_tells_no_address)


class UsageError(Exception):
    """An answer that cannot be used. Says what kind of answer it was, and nothing that was in it."""


def _questions(label: tuple[str, str] | None, pod_labels: tuple[str, str] = POD_LABELS) -> list[str]:
    """``label`` tells the cluster where a Prometheus has several. Every part of a question names its values.
    ``pod_labels`` are for the engines. An exporter of GPUs tells the pod itself, however it is scraped."""
    pod_of = ", ".join(pod_labels)
    server = f"{pod_of}, engine, engine_index, dp_rank"  # one engine, however often it is scraped
    scope = [f"{label[0]}={json.dumps(label[1], ensure_ascii=False)}"] if label else []

    def of(name: str, *more: str) -> str:
        return f"{name}{{{', '.join([*more, *scope])}}}"

    def named(kind: str, *parts: str) -> str:
        return f'label_replace({" or ".join(parts)}, "kind", "{kind}", "", "")'

    def total(name: str, *more: str) -> str:
        return f"sum by ({pod_of}) (max by ({server}) (avg_over_time({of(name, *more)}[5m])))"

    def all_the_time(name: str, *more: str) -> str:
        """Above 0 in all of the 5 minutes, and there when they began."""
        series = of(name, *more)
        return f"max by ({pod_of}) (min_over_time({series}[5m]) and {series} offset 5m) > 0"

    def rate(name: str) -> str:
        each = f"max by ({server}, is_streaming, priority) (rate({of(name)}[5m]))"
        return f"60 * sum by ({pod_of}) ({each})"

    def appeared(name: str) -> str:
        """A counter begins with its first request. What it says then may be older than it looks."""
        return f"max by ({pod_of}) ({of(name)} unless {of(name)} offset 5m) > 0"

    def gpus(name: str) -> str:
        return f"max by ({_GPU}) (avg_over_time({of(name)}[5m]))"

    return [
        named("running", total("vllm:num_requests_running"), total("sglang:num_running_reqs", 'priority=""')),
        " or ".join(named(kind, total(*of_)) for kind, of_ in _WAITING.items()),
        " or ".join(named(f"stuck_{kind}", all_the_time(*of_)) for kind, of_ in _WAITING.items()),
        named("kv", *(f"max by ({pod_of}) (avg_over_time({of(name)}[5m]))" for name in _KV)),
        f'{named("rpm", *map(rate, _FINISHED))} or {named("appeared", *map(appeared, _FINISHED))}',
        " or ".join((
            named("dev", gpus("DCGM_FI_DEV_GPU_UTIL_RATIO"), f'{gpus("DCGM_FI_DEV_GPU_UTIL")} / 100'),
            named("gr", gpus("DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO"), gpus("DCGM_FI_PROF_GR_ENGINE_ACTIVE")),
        )),
    ]


async def _ask(http: httpx.AsyncClient, conn: PrometheusConnection, query: str) -> list[tuple[dict, float]]:
    async with http.stream(
        "POST", conn.url + _PATH, data={"query": query, "timeout": f"{_PATIENCE}s"}, timeout=_PATIENCE,
        headers={"Accept-Encoding": "identity"} | ({"Authorization": f"Bearer {conn.token}"} if conn.token else {}),
        follow_redirects=False,
    ) as response:
        if response.status_code != 200:
            raise UsageError(f"HTTP {response.status_code}")
        body = bytearray()
        async for chunk in response.aiter_raw():  # as sent: something packed may be much larger than it looks
            body += chunk
            if len(body) > _ANSWER:
                raise UsageError("answer too large")
    try:
        answer = json.loads(body)
        if answer["status"] != "success" or answer["data"]["resultType"] != "vector":
            raise ValueError
        return [(row["metric"], float(row["value"][1])) for row in answer["data"]["result"]]
    except (ValueError, KeyError, TypeError, IndexError):
        raise UsageError("unexpected answer") from None


class _Told:
    """What the answers say: of each pod a value by kind, and how busy each of its GPUs is."""

    def __init__(self, pod_labels: tuple[str, str] = POD_LABELS):
        self.pod_labels = pod_labels
        self.values: dict[str, dict[tuple[str, str], float]] = defaultdict(dict)
        self.gpus: dict[tuple[str, str], dict[tuple, float]] = defaultdict(dict)

    def add(self, rows: list[tuple[dict, float]]) -> None:
        for labels, value in rows:
            if not math.isfinite(value) or value < 0:
                continue
            if labels["kind"] in ("dev", "gr"):
                # The pod that holds a GPU is not the one of the exporter that tells about it.
                pod = (labels.get("exported_namespace") or labels.get("namespace"),
                       labels.get("exported_pod") or labels.get("pod"))
                # The first does not know parts of a GPU, and is 0 where the exporter cannot tell whose the work is.
                of, key = self.gpus[pod], (labels.get("gpu"), labels.get("GPU_I_ID"))
            else:
                of, key = self.values[labels["kind"]], tuple(labels.get(name) for name in self.pod_labels)
            of[key] = max(value, of.get(key, 0))


def _waiting(say) -> tuple[float | None, bool]:
    """How many requests of a pod wait, and whether some have waited for room all the time."""
    full = (say("kv") or 0) > _FULL
    if (waits := say("capacity")) is not None:
        return waits, bool(say("stuck_capacity"))
    if (waits := say("waiting")) is not None:
        return waits, full and bool(say("stuck_waiting"))
    if (waits := say("queue")) is not None:
        blocked = (say("prealloc") or 0) if full else 0  # these wait for room, or only for Prefill
        return waits + blocked, bool(say("stuck_queue") or full and say("stuck_prealloc"))
    return None, False


def _added_up(told: _Told, pods: dict[tuple[str, str], Pod], engine: str | None) -> dict:
    """The pods of one workload together."""
    mean, busiest = {}, {}
    numbers: dict[str, list[float]] = defaultdict(list)
    util_read, engine_read, asked, stuck = True, engine is not None, False, 0
    for name, pod in pods.items():
        def say(kind: str, name=name) -> float | None:
            return told.values[kind].get(name) if kind in told.values else None

        if pod.gpus:
            busy = [min(1.0, value) for value in told.gpus.get(name, {}).values()]
            held = sum(pod.gpus.values())
            util_read = util_read and len(busy) >= held
            for pool, gpus in pod.gpus.items() if busy else ():
                if known := gpus * min(len(busy), held) // held:
                    all_ = mean.setdefault(pool, [0.0, 0])
                    all_[0] += sum(busy) / len(busy) * known
                    all_[1] += known
                    busiest[pool] = max(busiest.get(pool, 0), round(max(busy), 4))
        waiting, held_up = _waiting(say)
        of = {"kv": say("kv"), "running": say("running"), "waiting": waiting, "rpm": say("rpm")}
        for kind, value in of.items():
            if value is not None:
                numbers[kind].append(value)
        if pod.serves and of["running"] is None:
            engine_read = False
        stuck += held_up
        asked = asked or any(of[k] for k in ("running", "waiting", "rpm")) or bool(say("appeared"))
    return {
        "util": {pool: [round(all_ / gpus, 4), gpus] for pool, (all_, gpus) in mean.items()},
        "busiest": busiest,
        "util_read": util_read,
        "engine": engine is not None,
        "engine_read": engine_read,
        "kv": round(max(numbers["kv"]), 4) if numbers["kv"] else None,
        **{k: round(sum(numbers[k]), 2) if numbers[k] else None for k in ("running", "waiting", "rpm")},
        "asked": asked,
        "stuck": stuck,
    }


async def read_usage(
    http: httpx.AsyncClient, conn: PrometheusConnection, pods: dict[tuple[str, str], Pod],
    engines: dict[tuple[str, str, str], str | None],
) -> dict[str, dict]:
    """The workloads of ``pods`` by "namespace/kind/name". ``engines`` tells which of them serve a model."""
    at_once = asyncio.Semaphore(_AT_ONCE)

    told = _Told(conn.pod_labels)

    async def ask(query: str) -> None:
        async with at_once:
            told.add(await _ask(http, conn, query))

    try:
        async with asyncio.TaskGroup() as group:
            for query in _questions(conn.cluster_label, conn.pod_labels):
                group.create_task(ask(query))
    except ExceptionGroup as failed:  # the first one has ended the others
        raise failed.exceptions[0] from None
    of_owner: dict[tuple, dict] = defaultdict(dict)
    for name, pod in pods.items():
        of_owner[pod.owner][name] = pod
    return {"/".join(owner): _added_up(told, of, engines.get(owner)) for owner, of in of_owner.items()}

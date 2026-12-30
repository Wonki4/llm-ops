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

_PATH = "/api/v1/query"
_PATIENCE = 10  # seconds, for a question. The caller has as many for all of them
_ANSWER = 8 * 1024 * 1024  # bytes
_AT_ONCE = 3  # questions
_FULL = 0.9  # of the KV cache: what waits then waits for room, whatever else it may wait for
_SERVER = "namespace, pod, engine, engine_index, dp_rank"  # one engine, however often it is scraped
_EXPORTED = "namespace, pod, exported_namespace, exported_pod"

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


def _questions(label: tuple[str, str] | None) -> list[str]:
    """``label`` tells the cluster where a Prometheus has several. Every part of a question names its values."""
    scope = [f"{label[0]}={json.dumps(label[1], ensure_ascii=False)}"] if label else []

    def of(name: str, *more: str) -> str:
        return f"{name}{{{', '.join([*more, *scope])}}}"

    def named(kind: str, *parts: str) -> str:
        return f'label_replace({" or ".join(parts)}, "kind", "{kind}", "", "")'

    def total(name: str, *more: str) -> str:
        return f"sum by (namespace, pod) (max by ({_SERVER}) (avg_over_time({of(name, *more)}[5m])))"

    def all_the_time(name: str, *more: str) -> str:
        """Above 0 in all of the 5 minutes, and there when they began."""
        series = of(name, *more)
        return f"max by (namespace, pod) (min_over_time({series}[5m]) and {series} offset 5m) > 0"

    def rate(name: str) -> str:
        each = f"max by ({_SERVER}, is_streaming, priority) (rate({of(name)}[5m]))"
        return f"60 * sum by (namespace, pod) ({each})"

    def appeared(name: str) -> str:
        """A counter begins with its first request. What it says then may be older than it looks."""
        return f"max by (namespace, pod) ({of(name)} unless {of(name)} offset 5m) > 0"

    def gpus(name: str) -> str:
        return f"avg by ({_EXPORTED}) (avg_over_time({of(name)}[5m]))"

    return [
        named("running", total("vllm:num_requests_running"), total("sglang:num_running_reqs", 'priority=""')),
        " or ".join(named(kind, total(*of_)) for kind, of_ in _WAITING.items()),
        " or ".join(named(f"stuck_{kind}", all_the_time(*of_)) for kind, of_ in _WAITING.items()),
        named("kv", *(f"max by (namespace, pod) (avg_over_time({of(name)}[5m]))" for name in _KV)),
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


def _by_pod(rows: list[tuple[dict, float]]) -> dict[str, dict[tuple[str, str], float]]:
    """The values by kind. The pod that holds a GPU is not the one of the exporter that tells about it."""
    found: dict[str, dict[tuple[str, str], float]] = defaultdict(dict)
    for labels, value in rows:
        pod = (labels.get("exported_namespace") or labels.get("namespace"),
               labels.get("exported_pod") or labels.get("pod"))
        if math.isfinite(value) and value >= 0:
            of = found[labels["kind"]]
            of[pod] = max(value, of.get(pod, 0))
    return found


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


def _added_up(values: dict[str, dict], pods: dict[tuple[str, str], Pod], engine: str | None) -> dict:
    """The pods of one workload together."""
    mean, busiest = {}, {}
    numbers: dict[str, list[float]] = defaultdict(list)
    util_read, engine_read, asked, stuck = True, engine is not None, False, 0
    for name, pod in pods.items():
        def say(kind: str, name=name) -> float | None:
            return values[kind].get(name) if kind in values else None

        if pod.gpus:
            # The first does not know parts of a GPU, and is 0 where the exporter cannot tell whose the work is.
            seen = [v for v in (say("dev"), say("gr")) if v is not None]
            util_read = util_read and bool(seen)
            busy = min(1.0, max(seen)) if seen else 0
            for pool, gpus in pod.gpus.items() if seen else ():
                all_ = mean.setdefault(pool, [0.0, 0])
                all_[0] += busy * gpus
                all_[1] += gpus
                busiest[pool] = max(busiest.get(pool, 0), round(busy, 4))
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

    async def ask(query: str) -> dict:
        async with at_once:
            return _by_pod(await _ask(http, conn, query))

    values: dict[str, dict] = {}
    try:
        async with asyncio.TaskGroup() as group:
            answers = [group.create_task(ask(query)) for query in _questions(conn.cluster_label)]
    except ExceptionGroup as failed:  # the first one has ended the others
        raise failed.exceptions[0] from None
    for answer in answers:
        values |= answer.result()
    of_owner: dict[tuple, dict] = defaultdict(dict)
    for name, pod in pods.items():
        of_owner[pod.owner][name] = pod
    return {"/".join(owner): _added_up(values, of, engines.get(owner)) for owner, of in of_owner.items()}

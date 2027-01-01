"""Which labels the metrics of the engines carry in a Prometheus.

How a cluster is scraped decides what the namespace and the pod are called there. With other names than the settings
have, the metrics look as if there were none. The connection test shows what is really there and offers better names.
"""

import json

import httpx

from app.services.cluster_prometheus import PrometheusConnection

_ANSWER = 8 * 1024 * 1024  # bytes
_SHOWN = 30  # labels

# One counter of each pod is enough to see its labels. Collectors of OpenTelemetry write _ instead of the colon.
_COUNTERS = "(vllm|sglang)[:_](time_to_first_token_seconds|e2e_request_latency_seconds)_count"

# The names in use elsewhere. Prometheus itself calls a label exported_… where a collector passes metrics on: the plain
# name then tells the collector, so that these come first.
_NAMESPACES = ("exported_namespace", "namespace", "kubernetes_namespace", "k8s_namespace_name", "k8s_namespace",
               "pod_namespace", "kube_namespace")
_PODS = ("exported_pod", "pod", "pod_name", "kubernetes_pod_name", "kubernetes_pod", "k8s_pod_name", "k8s_pod",
         "kube_pod_name", "kube_pod")

_MESSAGES = {
    "found": "Serving metrics were found.",
    "better_labels": "Serving metrics were found, but other labels tell more about their pods.",
    "other_labels": "Serving metrics were found, but not with these names for the namespace and the pod.",
    "no_pod_label": "Serving metrics were found, but no label that tells the namespace and the pod.",
    "renamed": "Serving metrics were found, but their names start with vllm_ or sglang_ instead of vllm: or sglang:.",
    "none": "No serving metrics were found in this scope.",
}


async def serving_series(client: httpx.AsyncClient, conn: PrometheusConnection) -> list[dict[str, str]]:
    """The labels of the engines that are scraped now, in the scope of the cluster."""
    selector = f'__name__=~"{_COUNTERS}"'
    if conn.cluster_label:
        selector += f",{conn.label_name}={json.dumps(conn.label_value, ensure_ascii=False)}"
    async with client.stream(
        "POST", f"{conn.url}/api/v1/query", data={"query": "{" + selector + "}", "timeout": "4s"}, timeout=5,
        headers={"Accept-Encoding": "identity"} | ({"Authorization": f"Bearer {conn.token}"} if conn.token else {}),
        follow_redirects=False,
    ) as response:
        response.raise_for_status()
        body = bytearray()
        async for chunk in response.aiter_raw():  # as sent: something packed may be much larger than it looks
            body += chunk
            if len(body) > _ANSWER:
                raise ValueError("The answer of Prometheus is too large")
    answer = json.loads(body)
    if answer["status"] != "success" or answer["data"]["resultType"] != "vector":
        raise ValueError("Unexpected answer of Prometheus")
    return [dict(row["metric"]) for row in answer["data"]["result"]]


def _readable(series: list[dict[str, str]]) -> list[dict[str, str]]:
    """Those whose metrics have the names that the portal asks for."""
    return [labels for labels in series if ":" in labels["__name__"]]


def _pods(series: list[dict[str, str]], names: tuple[str, str]) -> set[tuple[str, str]]:
    return {(labels[names[0]], labels[names[1]]) for labels in series if labels.get(names[0]) and labels.get(names[1])}


def labels_differ(series: list[dict[str, str]], names: tuple[str, str], pods: set[tuple[str, str]]) -> bool:
    """Whether ``pods`` seem to have no metrics only because the labels are called otherwise than ``names``."""
    series = _readable(series)
    if not series:
        return False
    if not _pods(series, names):
        return True
    wanted = {pod for _, pod in pods}
    return any(
        labels.get(names[1]) not in wanted and not wanted.isdisjoint(labels.values()) for labels in series
    )


def _better(series: list[dict[str, str]], names: tuple[str, str]) -> tuple[str, str] | None:
    """Usual names that tell more pods than ``names``, or the same pods without taking a collector for one."""
    there = set().union(*series)
    pairs = [(ns, pod) for ns in _NAMESPACES if ns in there for pod in _PODS if pod in there]

    def worth(pair):
        return len(_pods(series, pair)), sum(name.startswith("exported_") for name in pair)

    best = max(pairs, key=worth, default=names)
    # Something in the pod itself may pass the metrics on: then both tell the same pods, and nothing needs a change.
    return best if worth(best) > worth(names) and _pods(series, best) != _pods(series, names) else None


def _labels(series: list[dict[str, str]], names: tuple[str, str], cluster: str | None) -> list[dict]:
    """Every label with a value of it, those that tell the pod first and from one and the same pod."""
    of = {names[0]: "namespace", names[1]: "pod"} | ({cluster: "cluster"} if cluster else {})
    examples = {}
    for labels in sorted(series, key=lambda labels: not (labels.get(names[0]) and labels.get(names[1]))):
        for name, value in labels.items():
            examples.setdefault(name, value)
    for name in ("__name__", "le"):
        examples.pop(name, None)
    used = [name for name in of if name in examples]
    others = sorted(examples.keys() - of.keys())
    return [{"name": name, "example": examples[name][:256], "use": of.get(name)} for name in (used + others)[:_SHOWN]]


async def probe_prometheus(conn: PrometheusConnection) -> dict:
    """Whether the query API answers, and whether the engines can be told by the names of the settings."""
    told = {"ok": True, "series_found": False, "pods": 0, "labels": [], "suggestion": None}
    try:
        async with httpx.AsyncClient() as client:
            series = await serving_series(client, conn)
            found = _readable(series)
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        # Nothing of the answer, the address or the token goes out.
        return told | {
            "ok": False, "state": "unreachable", "series_found": None,
            "message": "Could not connect to the Prometheus query API. Check the URL and the token.",
        }
    if not found:
        state = "renamed" if series else "none"
    else:
        told["pods"] = len(_pods(found, conn.pod_labels))
        better = _better(found, conn.pod_labels)
        if better:
            told["suggestion"] = {"namespace": better[0], "pod": better[1], "pods": len(_pods(found, better))}
        told["labels"] = _labels(found, better or conn.pod_labels, conn.label_name)
        told["series_found"] = told["pods"] > 0
        state = (
            ("better_labels" if told["pods"] else "other_labels") if better
            else "found" if told["pods"] else "no_pod_label"
        )
    return told | {"state": state, "message": "Connected to the Prometheus query API. " + _MESSAGES[state]}

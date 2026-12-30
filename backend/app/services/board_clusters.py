"""The clusters of the board as the worker last read them, each once, and their GPUs."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

LITELLM, DEFAULT = "litellm", "default"  # sources that are no registered cluster
NOT_CONNECTED, SETTINGS = "not_connected", "settings"  # why nothing is known of how busy a cluster is
_LATE = timedelta(minutes=3)
_USAGE = ("read", "late", "settings", "none", None)  # of a cluster that is read twice the first of these tells


@dataclass
class Read:
    """A source as the worker last stored it."""

    source: str
    name: str | None  # only registered clusters have one
    seen_at: datetime | None
    error: str | None
    data: dict | None
    usage: dict | None = None
    usage_seen_at: datetime | None = None
    usage_error: str | None = None

    def late(self, now: datetime) -> bool:
        return self.seen_at is None or now - self.seen_at > _LATE

    def usage_state(self, now: datetime) -> str | None:
        """Whether it is known how busy the GPUs are, or else why not. None: nobody has asked yet."""
        if self.usage and self.usage_seen_at and now - self.usage_seen_at <= _LATE:
            return "read"
        if self.usage_error in (NOT_CONNECTED, SETTINGS):
            return "none" if self.usage_error == NOT_CONNECTED else "settings"
        return "late" if self.usage_seen_at or self.usage_error else None


@dataclass
class Cluster:
    id: str
    name: str | None
    late: bool
    partial: bool
    pools: list[dict]
    namespaces: dict[str, dict]
    workloads: dict[tuple[str, str, str], dict]  # by namespace, kind and name
    usage_from: Read | None = None  # not that of a cluster that is late
    usage: dict[tuple[str, str, str], dict] = field(default_factory=dict)  # only of the last minutes

    def tells(self, ns: str, *kinds: str) -> bool:
        """Whether something that is not here is not there either."""
        found = self.namespaces.get(ns)
        return not self.late and found is not None and not set(kinds) & set(found["unavailable"])

    def add(self, other: "Cluster") -> None:
        """What another reading of the same cluster saw in namespaces that this one did not look into."""
        if other.late and not self.late:
            return
        new = other.namespaces.keys() - self.namespaces.keys()
        self.namespaces |= {ns: other.namespaces[ns] for ns in new}
        for key, workload in other.workloads.items():
            if key[0] not in new:
                continue
            if mine := self.workloads.get(key):
                mine["desired"] = workload["desired"]
            elif self.partial or not workload["gpus"]:  # who sees all pods would have seen these
                self.workloads[key] = workload

    def take_usage(self, reads: list[Read], now: datetime) -> None:
        """``reads`` are all readings of this cluster. Only one of them may be connected with its Prometheus."""
        if self.late:
            return
        read = self.usage_from = min(reads, key=lambda r: _USAGE.index(r.usage_state(now)))
        if read.usage_state(now) != "read":
            return
        theirs = {(w["ns"], w["kind"], w["name"]): list(w["gpus"]) for w in read.data["workloads"]}
        for key, workload in self.workloads.items():
            if not (of := read.usage["workloads"].get("/".join(key))):
                continue
            mine, named = list(workload["gpus"]), theirs.get(key, [])
            # Each registration may have a name of its own for a type of GPU.
            names = zip(named, mine, strict=True) if len(named) == len(mine) == 1 else zip(mine, mine, strict=True)
            self.usage[key] = _by_pool(of, dict(names))


def _by_pool(of: dict, names: dict[str, str]) -> dict:
    """The usage of a workload with the names of its pools changed, and without pools that it has left."""
    def renamed(values: dict | None) -> dict:
        return {names[pool]: value for pool, value in (values or {}).items() if pool in names}

    now = of["now"]
    return {
        "now": now and now | {"util": renamed(now["util"])}, "high": of["high"] | {"util": renamed(of["high"]["util"])},
        "idle": renamed(of["idle"]) or None,
    }


def merge(reads: list[Read], now: datetime) -> tuple[list[Cluster], dict[str, str]]:
    """Clusters that share a node or an address are one: registered twice, or the portal's own kubeconfig is for it too.

    The second value tells for each source which cluster stands for it. One that was never read stands for itself.
    """
    found: list[tuple[Cluster, set[str], list[Read]]] = []
    stands_for = {read.source: read.source for read in reads}

    def best_first(read: Read) -> tuple:
        return read.late(now), read.data["partial"], read.source == DEFAULT, read.name or ""

    for read in sorted((r for r in reads if r.data), key=best_first):
        data = read.data
        cluster = Cluster(
            read.source, read.name, read.late(now), data["partial"], data["pools"], dict(data["namespaces"]),
            {(w["ns"], w["kind"], w["name"]): dict(w) for w in data["workloads"]},
        )
        uids = set(data["uids"])
        if same := next((one for one in found if one[1] & uids), None):
            same[0].add(cluster)
            same[2].append(read)
            stands_for[read.source] = same[0].id
        else:
            found.append((cluster, uids, [read]))
    for cluster, _, of in found:
        cluster.take_usage(of, now)
    return [cluster for cluster, _, _ in found], stands_for


def pools_of(clusters: list[Cluster]) -> list[dict]:
    """A bar for each type of GPU in each cluster. What is used is what the pods of the board hold."""
    bars = []
    for cluster in clusters:
        used: dict[str, int] = {}
        for workload in cluster.workloads.values():
            for key, gpus in workload["gpus"].items():
                used[key] = used.get(key, 0) + gpus
        known = {f"{p['type'] or ''}|{p['resource']}": p for p in cluster.pools}
        nothing = dict.fromkeys(("total", "free", "most_free", "unusable"))
        for key in [*known, *(k for k in used if k not in known)]:
            type_, _, resource = key.partition("|")
            bars.append(
                {"id": f"{cluster.id}|{key}", "cluster_id": cluster.id, "cluster": cluster.name}
                | {"type": type_ or None, "resource": resource, "used": used.get(key, 0)}
                | {k: known.get(key, nothing)[k] for k in nothing}
                | {"partial": cluster.partial, "late": cluster.late}
            )
    return sorted(bars, key=lambda b: (b["cluster"] is None, b["cluster"] or "", b["type"] is None, b["id"]))

"""One board from the called name to the GPUs: who answers for whom, what belongs together, and what is wrong.

A pure function of what the worker stored and what the portal knows. The screen draws the result as it is.
"""

import re
from collections import defaultdict
from collections.abc import Container, Iterable
from datetime import datetime, timedelta
from functools import partial
from statistics import mean
from urllib.parse import urlsplit

from app.services.board_cluster import POD_NAME, shared_labels
from app.services.board_clusters import DEFAULT, LITELLM, Cluster, Read, merge, pools_of
from app.services.input_rules import in_effect
from app.services.llmd_manifests import llmd_service_name, stack_selector
from app.services.model_deployment_manifests import LABEL_OWNER, PORTAL_OWNERS, k8s_resource_names
from app.services.pd_serving import LABEL_PD_ROLE, LABEL_ROLE, ROLES
from app.services.serving_topology import _endpoint, _route_indexes, _route_targets

__all__ = ["DEFAULT", "LITELLM", "build_board", "service_address"]

MOST = 6  # cells of a kind in a group, the one for the rest included
_NUMBERS = {"kv": max, "running": sum, "waiting": sum, "rpm": sum}  # of an engine, and how those of two are one
_POD_TROUBLES = ("waiting", "crash", "image", "slow")
# The worst first: nobody answers, it answers slowly, with less or otherwise than it should, and it only costs GPUs.
_LEVELS = ("stopped", "worse", "spare")
_ORDER = ("no_ready", "no_router", "dead_address", "queue", *_POD_TROUBLES, "missing_model", "no_name")
_BENCHMARK_SERVER = "llmops-bench-serving"  # label "app" of the servers that a benchmark starts for itself


def service_address(base: str | None) -> tuple[str, str] | None:
    """The service and the namespace of an address that only exists inside a cluster."""
    parts = (urlsplit(base).hostname or "").rstrip(".").split(".") if base else []
    return (parts[0], parts[1]) if parts[2:] in (["svc"], ["svc", "cluster", "local"]) else None


# ─── Deployments ────────────────────────────────────────────


def _total(counts: Iterable[int | None]) -> int | None:
    counts = list(counts)
    return None if None in counts else sum(counts)


def _known(values: Iterable[float | None], add) -> float | None:
    values = [value for value in values if value is not None]
    return add(values) if values else None


def _pools(cluster_id: str, workload: dict, usage: dict | None) -> dict[str, dict]:
    """How busy the GPUs of a workload are, by pool, and of how many of them that is known."""
    now, high = (usage and usage["now"] or {}).get("util", {}), usage["high"]["util"] if usage else {}
    found = {}
    for pool, gpus in workload["gpus"].items():
        mean_, known = now.get(pool, (None, 0))
        if known or pool in high:
            found[f"{cluster_id}|{pool}"] = {"now": mean_, "known": min(known, gpus), "high": high.get(pool)}
    return found


def _usage(cluster: Cluster, parts: list[tuple[str | None, dict]]) -> dict | None:
    """How busy a deployment is. None: nobody tells anything of it."""
    told = []
    for role, workload in parts:
        if not workload["gpus"] and not workload["engine"]:
            continue
        of = cluster.usage.get((workload["ns"], workload["kind"], workload["name"]))
        numbers = {when: {k: (of and of[when] or {}).get(k) for k in _NUMBERS} for when in ("now", "high")}
        told.append({"role": role} | numbers | {"pools": _pools(cluster.id, workload, of)})
    if not any(part["pools"] or _known([*part["now"].values(), *part["high"].values()], len) for part in told):
        return None
    now, pools = {}, defaultdict(list)
    for kind, add in _NUMBERS.items():
        # A request is done by both, so that it would count twice.
        of = [part for part in told if kind in ("kv", "waiting") or part["role"] != "prefill"]
        now[kind] = _known((part["now"][kind] for part in of), add)
    for part in told:
        for pool, values in part["pools"].items():
            pools[pool].append(values)
    return {"now": now, "parts": told, "pools": {pool: _added_up(of) for pool, of in pools.items()}}


def _added_up(pools: list[dict]) -> dict:
    known = sum(of["known"] for of in pools)
    busy = sum(of["now"] * of["known"] for of in pools if of["known"])
    high = _known((of["high"] for of in pools), max)
    return {"now": round(busy / known, 4) if known else None, "known": known, "high": high}


def _hardly_used(cluster: Cluster, parts: list[tuple[str | None, dict]]) -> dict[str, int]:
    """The GPUs that did nothing for days. Of Prefill and Decode only when that is so for both."""
    found = {}
    for _, workload in parts:
        if not workload["gpus"] and not workload["engine"]:
            continue
        of = cluster.usage.get((workload["ns"], workload["kind"], workload["name"]))
        if not of or not of["idle"]:
            return {}
        for pool, gpus in of["idle"].items():
            id_ = f"{cluster.id}|{pool}"
            found[id_] = found.get(id_, 0) + min(gpus, workload["gpus"][pool])
    return found


def _unit(name: str, cluster_id: str, cluster: Cluster | None, ns: str, parts: list[tuple[str | None, dict]]) -> dict:
    """A deployment as the board draws it: one of Kubernetes, or Prefill and Decode together."""
    gpus, waiting, troubles = {}, {}, {}
    for _, workload in parts:
        for of, into in ((workload["gpus"], gpus), (workload["waiting"], waiting)):
            for key, n in of.items():
                into[f"{cluster_id}|{key}"] = into.get(f"{cluster_id}|{key}", 0) + n
        for kind, seen in workload["troubles"].items():
            all_ = troubles.setdefault(kind, {"kind": kind, "count": 0, "pods": []})
            all_["count"] += seen["count"]
            all_["pods"] += seen["pods"]
    shown = ("name", "ready", "desired", "per_pod")
    return {
        "id": f"{cluster_id}/{ns}/{parts[-1][1]['name'] if parts else name}",
        "name": name,
        "cluster_id": cluster_id,
        "cluster": cluster and cluster.name,
        "ns": ns,
        "engine": next((w["engine"] for _, w in parts if w["engine"]), None),
        "ready": _total(w["ready"] for _, w in parts),
        "desired": _total(w["desired"] for _, w in parts),
        "per_pod": max((w["per_pod"] for _, w in parts), default=0),
        "gpus": gpus,
        "usage": cluster and _usage(cluster, parts),
        "waiting": waiting,
        "troubles": [troubles[kind] for kind in _POD_TROUBLES if kind in troubles],
        "roles": [{"role": role} | {k: w[k] for k in shown} for role, w in parts if role],
        "deployment_id": None,
        "temporary": False,  # a validation or a benchmark started it for itself
        "service": False,  # only a service, with no deployment behind it that could be found
        "gone": False,  # the portal has it, its cluster does not
        "late": cluster is None or cluster.late,
    }


def _role(workload: dict) -> str | None:
    for labels in workload["labels"]:
        for key in (LABEL_PD_ROLE, LABEL_ROLE):
            if labels.get(key) in ROLES:
                return labels[key]
    return None


class _Units:
    """The deployments of all clusters, and how to find them."""

    def __init__(self, clusters: list[Cluster], stands_for: dict[str, str], names: dict[str, str | None], deployments):
        """``deployments`` with those that are being taken away again."""
        self.clusters = {c.id: c for c in clusters}
        self.stands_for, self.names = stands_for, names
        self.all: dict[str, dict] = {}
        self.of_workload: dict[tuple[str, str, str, str], str] = {}  # cluster, namespace, kind, name
        self.in_ns: dict[tuple[str, str], list[dict]] = defaultdict(list)
        self.of_deployment: dict[str, str] = {}
        self.of_others: set[str] = set()  # a portal made them, but not this one, or it has forgotten them
        self.idle: dict[str, dict[str, int]] = {}  # GPUs that were hardly used, by deployment and pool
        self.stuck: dict[str, int] = {}  # pods where requests wait for room, by deployment
        owner = {}
        for dep in deployments:
            place = self.cluster_id(dep.cluster_id), dep.namespace
            for key, name in k8s_resource_names(dep).items():
                if key.endswith("deployment"):
                    owner[*place, name] = dep
        for cluster in clusters:
            self._add(cluster, owner)

    def cluster_id(self, registered) -> str:
        source = str(registered) if registered else DEFAULT
        return self.stands_for.get(source, source)

    def _add(self, cluster: Cluster, owner: dict) -> None:
        parts: dict[tuple, list[tuple[str | None, dict]]] = defaultdict(list)
        for workload in cluster.workloads.values():
            ns, name, role = workload["ns"], workload["name"], _role(workload)
            self.in_ns[cluster.id, ns].append(workload)
            if (dep := owner.get((cluster.id, ns, name))) and dep.validation_state != "retired":
                parts[ns, "portal", str(dep.id)].append((role, workload))
            elif role:
                parts[ns, "pair", re.sub(rf"(^|-){role}(?=-|$)", "", name)].append((role, workload))
            else:
                parts[ns, workload["kind"], name].append((None, workload))
        for (ns, kind, key), found in list(parts.items()):
            if kind == "pair" and {role for role, _ in found} != set(ROLES):  # only one half, or not a pair at all
                del parts[ns, kind, key]
                for _, workload in found:
                    parts[ns, workload["kind"], workload["name"]].append((None, workload))
        for (ns, kind, key), found in parts.items():
            made_for = owner.get((cluster.id, ns, found[0][1]["name"]))
            dep = made_for if kind == "portal" else None
            if len(found) == 1:
                found = [(None, found[0][1])]
            found.sort(key=lambda part: ROLES.index(part[0]) if part[0] else 0)
            unit = _unit(dep.model_name if dep else key, cluster.id, cluster, ns, found)
            labels = [one for _, workload in found for one in workload["labels"]]
            if dep:
                unit["deployment_id"] = str(dep.id)
                self.of_deployment[str(dep.id)] = unit["id"]
            unit["temporary"] = (
                made_for.validation_state in ("candidate", "retired") if made_for
                else any(one.get("app") == _BENCHMARK_SERVER for one in labels)
            )
            if unit["id"] in self.all:  # two kinds of owner with the same name
                unit["id"] += f"/{found[0][1]['kind']}"
            self.all[unit["id"]] = unit
            if not made_for and any(one.get(LABEL_OWNER) in PORTAL_OWNERS for one in labels):
                self.of_others.add(unit["id"])
            if unit["usage"] and (idle := _hardly_used(cluster, found)):
                self.idle[unit["id"]] = idle
            used = (cluster.usage.get((ns, w["kind"], w["name"])) for _, w in found)
            self.stuck[unit["id"]] = sum(of["now"]["stuck"] for of in used if of and of["now"])
            for _, workload in found:
                self.of_workload[cluster.id, ns, workload["kind"], workload["name"]] = unit["id"]

    def picked_by(self, cluster_id: str, ns: str, selector: dict) -> list[str]:
        """A service for a single pod leads to the owner of the pod: more is not kept of it."""
        owner, shared = selector.get(POD_NAME, "").rpartition("-")[0], shared_labels(selector)
        if not owner and not shared:
            return []
        found = {
            self.of_workload[cluster_id, ns, w["kind"], w["name"]]: None
            for w in self.in_ns[cluster_id, ns]
            if owner in ("", w["name"]) and any(shared.items() <= one.items() for one in w["labels"])
        }
        return list(found)

    def recorded(self, name: str, registered, ns: str, desired: int | None, dep=None) -> str:
        """Where the portal says a model runs, whether or not its cluster has shown it."""
        cluster_id = self.cluster_id(registered)
        found = (
            self.of_deployment.get(str(dep.id)) if dep else self.of_workload.get((cluster_id, ns, "Deployment", name))
        )
        if found:
            return found
        cluster = self.clusters.get(cluster_id)
        unit = _unit(name, cluster_id, cluster, ns, [])
        gone = cluster is not None and cluster.tells(ns, "Deployment", "Pod")
        unit |= {
            "cluster": cluster.name if cluster else self.names.get(cluster_id), "gone": gone,
            "ready": 0 if gone else None, "desired": desired if desired is not None else (0 if gone else None),
            "deployment_id": str(dep.id) if dep else None,
        }
        if dep:  # something else may have the name
            unit["id"] = f"{cluster_id}/{ns}/portal/{dep.id}"
        self.all.setdefault(unit["id"], unit)
        return unit["id"]

    def only_service(self, cluster: Cluster, ns: str, service: str, name: str, *, empty: bool) -> str:
        """A service without deployments. ``empty``: there are none, rather than that they could not be found."""
        unit = _unit(name, cluster.id, cluster, ns, [])
        count = 0 if empty else None
        unit |= {"id": f"{cluster.id}/{ns}/service/{service}", "service": True, "ready": count, "desired": count}
        self.all.setdefault(unit["id"], unit)
        return unit["id"]


# ─── Models ─────────────────────────────────────────────────


class _Names:
    """What LiteLLM can be asked for."""

    def __init__(self, data: dict):
        self.aliases = {a: to for a, to in data["aliases"].items() if a != to}
        self.entries: dict[str, list[dict]] = defaultdict(list)
        for entry in data["models"]:
            if entry["name"] not in self.aliases:  # LiteLLM may list an alias as a model of its own
                self.entries[entry["name"]].append(entry)
        self.of_id = {entry["id"]: entry["name"] for entry in data["models"]}
        self.patterns = [
            (re.compile(".*".join(map(re.escape, name.split("*")))), name) for name in self.entries if "*" in name
        ]
        self.fallbacks: dict[str, list[dict]] = defaultdict(list)
        for one in data["fallbacks"]:
            if one["to"]:
                self.fallbacks[one["from"]].append({"kind": one["kind"], "to": one["to"]})

    def entries_of(self, name: str) -> list[dict]:
        """``openai/*`` stands for every name that looks like it."""
        if name in self.entries:
            return self.entries[name]
        return next((self.entries[wild] for pattern, wild in self.patterns if pattern.fullmatch(name)), [])

    def answers(self, name: str) -> str:
        """LiteLLM follows an alias once. It takes the id of an entry for a name, too."""
        to = self.aliases.get(name, name)
        return self.of_id.get(to, to)

    def has(self, name: str) -> bool:
        return name in self.aliases or self.is_model(name)

    def is_model(self, name: str) -> bool:
        return name in self.of_id or bool(self.entries_of(name))


class _Routes:
    """From the address of a model to its deployments, the way the routing graph finds them."""

    def __init__(self, clusters: list[Cluster], units: _Units, stacks):
        self.units, self.clusters = units, {c.id: c for c in clusters}
        self.indexes = _route_indexes({(c.id, ns): data for c in clusters for ns, data in c.namespaces.items()})
        self.stacks = {(units.cluster_id(s.cluster_id), s.namespace, llmd_service_name(s)): s for s in stacks}
        self.unknown_routers: set[tuple[str, str]] = set()  # where one may lead to servers without our seeing it
        self.seen: dict[str, tuple[list[str], int, list[tuple[str, str | None]], list[str]]] = {}

    def follow(self, base: str | None) -> tuple[list[str], int, list[tuple[str, str | None]], list[str]]:
        """The deployments behind an address, in how many places it exists, the routers there that do not answer, each
        as its name and its cluster, and the deployments that can be reached all the same."""
        if not base:
            return [], 0, [], []
        if base not in self.seen:
            targets = _route_targets(_endpoint(base), *self.indexes)
            places = sorted({(cid, ns, service) for cid, ns, _, service, _ in targets})
            behind = {place: self._behind(*place) for place in places}
            down = [place for place in places if self._router_is_down(*place)]
            found = {unit: None for units in behind.values() for unit in units}
            reached = {unit: None for place, units in behind.items() if place not in down for unit in units}
            routers = [(service, self.clusters[cluster_id].name) for cluster_id, _, service in down]
            self.seen[base] = list(found), len(places), routers, list(reached)
        return self.seen[base]

    def _router_is_down(self, cluster_id: str, ns: str, service: str) -> bool:
        """The servers behind an llm-d stack are found without its router, but nobody reaches them without it."""
        cluster = self.clusters[cluster_id]
        if (cluster_id, ns, service) not in self.stacks or not cluster.tells(ns, "Pod", "Service"):
            return False
        routers = self.units.picked_by(cluster_id, ns, cluster.namespaces[ns]["services"].get(service) or {})
        return not any(self.units.all[router]["ready"] for router in routers)

    def _behind(self, cluster_id: str, ns: str, service: str) -> list[str]:
        cluster, stack = self.clusters[cluster_id], self.stacks.get((cluster_id, ns, service))
        services = cluster.namespaces[ns]["services"]
        if stack:
            selector = stack_selector(stack.values_snapshot or stack.helm_values or {})
        else:
            selector = services.get(service)
        found = self.units.picked_by(cluster_id, ns, selector or {})
        exists = service in services
        if not stack and exists and (not selector or found and not any(self.units.all[u]["engine"] for u in found)):
            self.unknown_routers.add((cluster_id, ns))
        if found:
            return found
        empty = cluster.tells(ns, "Pod", "Deployment", "Service") and (not exists or bool(selector))
        return [self.units.only_service(cluster, ns, service, stack.name if stack else service, empty=empty)]


def _model(name: str, names: _Names, routes: _Routes, records: dict[str, list[str]], dead) -> dict:
    units, providers, nowhere, places, down, answered = {}, set(), [], 1, {}, False
    for entry in names.entries_of(name):
        behind, at, routers, reached = routes.follow(entry["base"])
        places = max(places, at)
        down |= dict.fromkeys(routers)
        behind = [*behind, *records.get(entry["id"], [])]
        if behind:
            can_answer = reached if routers else behind
            answered |= any(_answers(routes.units.all[unit]) is not False for unit in can_answer)
        else:
            answered |= bool(entry["provider"]) or not dead(entry["base"])
        units |= dict.fromkeys(behind)
        if not behind and entry["provider"]:
            providers.add(entry["provider"])
        elif not behind:
            nowhere.append(entry["base"])
    return {
        "name": name,
        "listed": name in names.entries,  # rather than only answered by a name such as ``openai/*``
        "units": list(units),
        "providers": sorted(providers),
        "unknown": len(nowhere),
        "addresses": sorted({base for base in nowhere if base}),
        "dead": any(dead(base) for base in nowhere),
        "same_address": places,
        "routers_down": list(down),
        "answered": answered,  # as far as anybody can tell
        "fallbacks": names.fallbacks.get(name, []),
    }


# ─── Groups ─────────────────────────────────────────────────


class _Together:
    """Which nodes hang together, whatever the way."""

    def __init__(self):
        self.parent: dict[tuple, tuple] = {}

    def find(self, node: tuple) -> tuple:
        self.parent.setdefault(node, node)
        while (above := self.parent[node]) != node:
            self.parent[node] = node = self.parent[above]
        return node

    def join(self, a: tuple, b: tuple) -> None:
        self.parent[self.find(a)] = self.find(b)


def _answers(unit: dict) -> bool | None:
    """Whether a deployment has a pod that can answer. None: that is not known. Prefill alone answers nobody."""
    if unit["late"]:
        return None
    ready = next((r["ready"] for r in unit["roles"] if r["role"] == "decode"), unit["ready"])
    return None if ready is None else ready > 0


def _weight(gpus: dict[str, int]) -> int:
    return sum(gpus.values())


def _too_many(items: list, keep, weight) -> list:
    """Which of a long list to fold: never those to keep, and else the lightest."""
    if len(items) <= MOST:
        return []
    kept = [i for i in items if keep(i)]
    rest = sorted((i for i in items if not keep(i)), key=lambda i: -weight(i))
    folded = {id(i) for i in rest[max(0, MOST - 1 - len(kept)):]}
    return [i for i in items if id(i) in folded] if len(folded) > 1 else []


def _group(called: list[dict], models: list[dict], units: list[dict]) -> dict:
    """In the order in which they are drawn: each in the middle of what it is linked to, so that few lines cross."""
    called.sort(key=lambda c: (c["text"] is None, c["name"]))
    cells: list[str] = []  # the models from top to bottom: once in every rule that they are in, then those in none
    ends: dict[str, list[float]] = defaultdict(list)
    own: dict[str, int] = {}  # where a model is in the rule of its own name: an alias leads there
    for c in called:
        for steps in (c["text"], c["media"]):
            if steps:
                ends[c["name"]].append(len(cells) + (len(steps) - 1) / 2)
            for step in steps or []:
                if step["model"] == c["name"]:
                    own.setdefault(c["name"], len(cells))
                cells.append(step["model"])
    in_rules = {name: n for n, name in reversed(list(enumerate(cells)))}
    models.sort(key=lambda m: (in_rules.get(m["name"], len(cells)), m["name"]))
    cells += [m["name"] for m in models if m["name"] not in in_rules]
    first = {name: n for n, name in reversed(list(enumerate(cells)))} | own
    called.sort(key=lambda c: (mean(ends[c["name"]] or [first.get(c["to"], len(cells))]), c["text"] is None, c["name"]))
    using = {m["name"]: m["units"] for m in models}
    leads = defaultdict(list)
    for n, name in enumerate(cells):
        for unit in using.get(name, []):
            leads[unit].append(n)
    units.sort(key=lambda u: (mean(leads[u["id"]] or [len(cells)]), u["name"], u["cluster"] or "", u["id"]))
    gpus = {}
    for unit in units:
        for pool, n in unit["gpus"].items():
            gpus[pool] = gpus.get(pool, 0) + n
    id_ = [*(c["name"] for c in called), *(m["name"] for m in models), *(u["id"] for u in units)][0]
    return {"id": id_, "called": called, "models": models, "units": units, "gpus": gpus}


def _fold_in(group: dict, wrong: set[str]) -> dict:
    """The cells of a group that only tell that there is more of the same."""
    drawn = {step["model"] for c in group["called"] for steps in (c["text"], c["media"]) for step in steps or []}
    gpus = {u["id"]: _weight(u["gpus"]) for u in group["units"]}

    def of_model(m: dict) -> int:
        return sum(gpus[u] for u in m["units"])

    return {
        "called": [c["name"] for c in _too_many(
            group["called"], lambda c: c["text"] or f"called:{c['name']}" in wrong, lambda c: 0)],
        "models": [m["name"] for m in _too_many(
            group["models"], lambda m: m["name"] in drawn or f"model:{m['name']}" in wrong, of_model)],
        "units": [u["id"] for u in _too_many(
            group["units"], lambda u: f"unit:{u['id']}" in wrong, lambda u: gpus[u["id"]])],
    }


# ─── What to look at ────────────────────────────────────────


def _problem(kind: str, level: str, item: str | None, name: str | None, *, count=0, target=None, via=None,
             models=(), clusters=()) -> dict:
    """``item`` is the cell to open, and ``models`` are all that have the problem, if it is one of models."""
    return {
        "kind": kind, "level": level, "item": item, "name": name, "more": max(0, len(models) - 1), "count": count,
        "target": target, "via": via, "models": list(models), "clusters": list(dict.fromkeys(clusters)),
    }


def _how_bad(problem: dict) -> tuple[int, int]:
    return _LEVELS.index(problem["level"]), _ORDER.index(problem["kind"])


def _in_group(group: dict, stuck: dict[str, int], can_be_nameless) -> list[dict]:
    """Of the pods, and of models that nobody answers for."""
    units = {u["id"]: u for u in group["units"]}
    found = []
    silent: dict[tuple, list[dict]] = defaultdict(list)
    cut_off: dict[str, list[tuple[dict, str | None]]] = defaultdict(list)

    def of_models(kind: str, models: list[dict], **more) -> dict:
        level = "worse" if all(model["answered"] for model in models) else "stopped"
        names = list(dict.fromkeys(model["name"] for model in models))
        return _problem(kind, level, f"model:{names[0]}", names[0], models=names, **more)

    for model in group["models"]:
        for router, cluster in model["routers_down"]:
            cut_off[router].append((model, cluster))
        if model["dead"]:
            found.append(of_models("dead_address", [model]))
        behind = [_answers(units[u]) for u in model["units"]]
        if behind and not any(b is not False for b in behind) and not model["providers"] and not model["unknown"]:
            silent[tuple(model["units"])].append(model)
    for behind, models in silent.items():
        clusters = [unit["cluster"] for unit in group["units"] if unit["id"] in behind]
        found.append(of_models("no_ready", models, clusters=clusters))
    for router, cut in cut_off.items():
        found.append(of_models("no_router", [m for m, _ in cut], target=router, clusters=[c for _, c in cut]))
    for unit in group["units"]:
        told = partial(_problem, item=f"unit:{unit['id']}", name=unit["name"], clusters=[unit["cluster"]])
        if count := stuck.get(unit["id"]):
            found.append(told("queue", "worse", count=count))
        if not unit["late"] and (group["models"] or unit["engine"]):
            found += [told(t["kind"], "worse", count=t["count"]) for t in unit["troubles"]]
        if not group["models"] and can_be_nameless(unit):
            found.append(told("no_name", "spare", count=_weight(unit["gpus"])))
    return found


def _missing(names: _Names, rules: list, called: Container[str]) -> list[dict]:
    """Rules, aliases and fallbacks that lead to a model that is not there. Only of an alias nobody else answers: the
    gateway passes over such a row of a rule, and a fallback is not needed until something else is wrong."""
    found = []

    def look(name: str, targets: Iterable[str], via: str, has=names.has) -> None:
        kind = "called" if name in names.aliases or via == "rule" and name in called else "model"
        item, name = (None, None) if name == "*" else (f"{kind}:{name}", name)
        level = "stopped" if via == "alias" else "worse"
        for target in dict.fromkeys(targets):
            if not has(target):
                found.append(_problem("missing_model", level, item, name, target=target, via=via))

    for rule in rules:
        look(rule.model, (s["model"] for steps in (rule.text_steps, rule.media_steps) for s in steps or []), "rule")
    for alias, target in names.aliases.items():
        look(alias, [target], "alias", names.is_model)  # an alias of an alias is not followed
    for name, fallbacks in names.fallbacks.items():
        if name == "*" or name in names.aliases or name in names.entries:
            look(name, (target for one in fallbacks for target in one["to"]), "fallback")
    return found


# ─── The board ──────────────────────────────────────────────


def build_board(
    litellm: Read, reads: list[Read], rules: Iterable, deployments: Iterable, externals: Iterable, stacks: Iterable,
    now: datetime,
) -> dict:
    """``rules``, ``deployments``, ``externals`` and ``stacks`` are rows of the portal's tables."""
    clusters, stands_for = merge(reads, now)
    deployments = list(deployments)
    units = _Units(clusters, stands_for, {r.source: r.name for r in reads}, deployments)
    deployments = [d for d in deployments if d.validation_state != "retired"]
    routes = _Routes(clusters, units, stacks)
    names = _Names(litellm.data or {"models": [], "aliases": {}, "fallbacks": []})
    sure = not litellm.late(now)
    rules = [rule for rule in rules if names.has(rule.model)]

    records: dict[str, list[str]] = defaultdict(list)
    for dep in deployments:
        if dep.litellm_model_id in names.of_id:
            unit = units.recorded(dep.model_name, dep.cluster_id, dep.namespace, dep.replicas, dep)
            records[dep.litellm_model_id].append(unit)
    for row in externals:
        if row.litellm_model_id in names.of_id:
            unit = units.recorded(row.deployment_name, row.cluster_id, row.namespace, None)
            records[row.litellm_model_id].append(unit)

    # Those that LiteLLM is about to know, or knows since it was read. A reading takes less than a minute.
    registering = {
        str(d.id) for d in deployments if d.litellm_model_id not in names.of_id and (
            d.updated_at > litellm.seen_at - timedelta(minutes=1) if d.litellm_model_id else d.litellm_wanted)
    } if sure else set()

    all_told = {cluster.id for cluster in clusters} == set(stands_for.values()) and bool(clusters)

    def dead(base: str | None) -> bool:
        """No cluster has the service, and each of them would have told."""
        at = service_address(base)
        return sure and at is not None and all_told and all(c.tells(at[1], "Service") for c in clusters)

    # Who is called, and who answers.
    called: dict[str, dict] = {}
    known = names.entries.keys() | names.aliases.keys()

    def steps_of(steps: list[dict] | None) -> list[dict] | None:
        return steps and [{"up_to": s["up_to"], "model": names.answers(s["model"])} for s in steps]

    for alias in names.aliases:
        called[alias] = {"name": alias, "to": names.answers(alias), "text": None, "media": None}
    for rule in rules:
        if follows := in_effect(rule.model, rule.text_steps, rule.media_steps, known):
            text, media = steps_of(follows["text"]), steps_of(follows["media"])
            called[rule.model] = {"name": rule.model, "to": None, "text": text, "media": media}
    leads_to = {
        name: {c["to"]} if c["to"] else {s["model"] for steps in (c["text"], c["media"]) for s in steps or []}
        for name, c in called.items()
    }
    wanted = [*names.entries, *(n for to in leads_to.values() for n in to if names.entries_of(n))]
    models = {name: _model(name, names, routes, records, dead) for name in dict.fromkeys(wanted)}
    # An address that cannot be followed, as that of a load balancer, may lead to any server.
    all_found = all(dead(base) for model in models.values() for base in model["addresses"])

    together = _Together()
    for name, targets in leads_to.items():
        together.find(("name", name))
        for target in targets & models.keys():
            together.join(("name", name), ("name", target))
    for name, model in models.items():
        together.find(("name", name))
        for unit in model["units"]:
            together.join(("name", name), ("unit", unit))
    for unit in units.all.values():
        if unit["engine"]:
            together.find(("unit", unit["id"]))
    parts: dict[tuple, tuple[list, list, list]] = defaultdict(lambda: ([], [], []))
    for kind, key in list(together.parent):
        of = parts[together.find((kind, key))]
        if kind == "unit":
            of[2].append(units.all[key])
        else:
            of[0].extend([called[key] | {"fallbacks": [] if key in models else names.fallbacks.get(key, [])}]
                         if key in called else [])
            of[1].extend([models[key]] if key in models else [])
    groups = sorted((_group(*of) for of in parts.values()), key=lambda g: (-_weight(g["gpus"]), g["id"]))

    def can_be_nameless(unit: dict) -> bool:
        """A server that holds GPUs and answers nobody. One that still starts will get its name when it is ready."""
        place = unit["cluster_id"], unit["ns"]
        return bool(
            sure and all_found and unit["gpus"] and unit["ready"] and not unit["late"] and not unit["temporary"]
            and unit["id"] not in units.of_others and unit["deployment_id"] not in registering
            and place not in routes.unknown_routers
            and units.clusters[place[0]].tells(place[1], "Service", "Ingress")
        )

    missing = _missing(names, rules, called) if sure else []
    problems, unfolded = [], []
    folded = {"single": [], "cloud": defaultdict(list), "unknown": [], "unlinked": []}
    for group in groups:
        here = {c["name"] for c in group["called"]} | {m["name"] for m in group["models"]}
        found = _in_group(group, units.stuck, can_be_nameless) + [m for m in missing if m["name"] in here]
        problems += [p | {"group": group["id"]} for p in found]
        if found or len(here) > 1:
            unfolded.append(group | {"folded": _fold_in(group, {p["item"] for p in found})})
        elif not group["models"]:
            folded["unlinked"] += group["units"]
        elif group["units"]:
            folded["single"].append(group | {"folded": _fold_in(group, set())})
        elif (model := group["models"][0])["providers"]:
            folded["cloud"][model["providers"][0]].append(model["name"])
        else:
            folded["unknown"].append({"name": model["name"], "addresses": model["addresses"]})
    problems += [m | {"group": None} for m in missing if m["name"] is None]

    for model in (m for group in groups for m in group["models"]):
        del model["routers_down"], model["answered"]  # told as problems

    drawn = {u["id"]: g for g in groups for u in g["units"]}
    others = [u for u in units.all.values() if u["id"] not in drawn and u["gpus"]]
    spare = {names.answers(to) for of in names.fallbacks.values() for one in of for to in one["to"]}

    def idle_lines(unit_id: str, pools: dict[str, int]) -> list[dict]:
        """GPUs that somebody else could have, and what speaks against it."""
        unit, group = units.all[unit_id], drawn.get(unit_id)
        note = None
        if group and not group["models"]:
            note = "no_name" if can_be_nameless(unit) else "unlinked"
        elif group and any(m["name"] in spare for m in group["models"] if unit_id in m["units"]):
            note = "fallback"
        highs = [part["high"]["rpm"] for part in unit["usage"]["parts"] if part["role"] != "prefill"]
        return [
            {"unit": unit_id, "group": group and group["id"], "name": unit["name"], "ns": unit["ns"], "pool": pool}
            | {"gpus": gpus, "util": unit["usage"]["pools"].get(pool, {}).get("high"), "rpm": _known(highs, sum)}
            | {"note": note} for pool, gpus in pools.items()
        ]

    idle = [line for unit_id, pools in units.idle.items() for line in idle_lines(unit_id, pools)]
    covered = {stands_for[c.id] for c in clusters if not c.late}
    fresh = [r.seen_at for r in (litellm, *reads) if not r.late(now)]
    return {
        "read_at": min(fresh).isoformat() if fresh else None,
        "late": [
            {"source": r.source, "name": r.name, "seen_at": r.seen_at and r.seen_at.isoformat(), "error": r.error}
            for r in (litellm, *reads) if r.late(now) and stands_for.get(r.source) not in covered
        ],
        "clusters": [{"id": r.source, "name": r.name} for r in reads if stands_for[r.source] == r.source],
        "pools": pools_of(clusters),
        "usage": [
            {"cluster_id": c.id, "name": c.name, "state": state, "error": c.usage_from.usage_error}
            | {"seen_at": (at := c.usage_from.usage_seen_at) and at.isoformat()}
            | {"days": c.usage_from.usage["days"] if state == "read" else None}
            for c in clusters if c.usage_from and (state := c.usage_from.usage_state(now))
        ],
        "idle": sorted(idle, key=lambda line: (-line["gpus"], line["name"], line["unit"], line["pool"])),
        "problems": sorted(problems, key=_how_bad),
        "groups": unfolded,
        "folded": {
            "single": folded["single"],
            "cloud": [
                {"provider": provider, "models": sorted(of)}
                for provider, of in sorted(folded["cloud"].items(), key=lambda kv: (-len(kv[1]), kv[0]))
            ],
            "unknown": folded["unknown"],
            "unlinked": folded["unlinked"],
            "others": sorted(others, key=lambda u: (-_weight(u["gpus"]), u["ns"], u["name"])),
        },
        "fallbacks_for_all": names.fallbacks.get("*", []),
    }

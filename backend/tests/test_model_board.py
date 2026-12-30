"""The board: what belongs together, what may be folded, what to look at, and that every GPU is counted once."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.services.board_clusters import Read
from app.services.model_board import build_board
from tests.played_cluster import GPU

NOW = datetime(2026, 12, 30, 12, tzinfo=UTC)
H200 = f"H200|{GPU}"


class Cluster:
    """What the worker stored of one cluster."""

    def __init__(self, source="a", name="A", *, total=128, seen=NOW, error=None, partial=False, uids=None):
        self.source, self.name, self.seen, self.error = source, name, seen, error
        self.usage, self.usage_seen, self.usage_error = None, None, None
        self.data = {
            "uids": uids or [f"node-of-{source}"], "partial": partial, "namespaces": {}, "workloads": [],
            "pools": [{"type": "H200", "resource": GPU, "total": total, "free": 12, "most_free": 4, "unusable": 0}],
        }

    def ns(self, name):
        empty = {"paths": [], "services": {}, "unavailable": []}
        return self.data["namespaces"].setdefault(name, empty)

    def runs(self, name, gpus=8, ns="serving", *, engine="vllm", ready=1, desired=None, labels=None, kind="Deployment",
             service=True, host=None, pool=H200, **troubles):
        """A deployment, and by default a service of the same name in front of it."""
        self.ns(ns)
        labels = labels or {"app": name}
        self.data["workloads"].append({
            "ns": ns, "kind": kind, "name": name, "engine": engine, "labels": [labels],
            "desired": ready if desired is None else desired, "pods": ready, "ready": ready, "per_pod": 8,
            "gpus": {pool: gpus} if gpus else {},
            "waiting": {pool: troubles["waiting"]} if "waiting" in troubles else {},
            "troubles": {k: {"count": n, "pods": [{"name": f"{name}-0", "message": "said"}]}
                         for k, n in troubles.items()},
        })
        if service:
            self.serves(name, ns, labels, host)

    def serves(self, service, ns="serving", selector=None, host=None):
        self.ns(ns)["services"][service] = selector or {}
        if host:
            self.ns(ns)["paths"].append([f"{service}-ing", host, "/", "Prefix", service])

    def uses(self, name, now=None, high=None, *, ns="serving", kind="Deployment", idle=None, stuck=0, **numbers):
        """What its Prometheus told: ``now`` and ``high`` by pool, and numbers of the engine as (now, high)."""
        kinds = ("kv", "running", "waiting", "rpm")
        self.usage = self.usage or {"days": 7, "workloads": {}}
        self.usage_seen = self.usage_seen or self.seen
        self.usage["workloads"][f"{ns}/{kind}/{name}"] = {
            "now": {"util": now or {}, "stuck": stuck} | {k: numbers.get(k, (None, None))[0] for k in kinds},
            "high": {"util": high or {}} | {k: numbers.get(k, (None, None))[1] for k in kinds},
            "idle": idle,
        }

    def read(self):
        return Read(self.source, self.name, self.seen, self.error, self.data,
                    self.usage, self.usage_seen, self.usage_error)


def model(name, base=None, mid=None, provider=None):
    return {"name": name, "id": mid or f"id-{name}", "base": base, "provider": provider}


def at(service, ns="serving"):
    return f"http://{service}.{ns}.svc/v1"


def litellm(*models, aliases=None, seen=NOW, error=None, **fallbacks):
    entries = [{"kind": "error", "from": "*" if name == "all" else name, "to": to} for name, to in fallbacks.items()]
    data = {"models": list(models), "aliases": aliases or {}, "fallbacks": entries}
    return Read("litellm", None, seen, error, data)


def rule(called, text, media=None):
    def steps(pairs):
        return pairs and [{"up_to": up_to, "model": name} for up_to, name in pairs]

    return SimpleNamespace(model=called, text_steps=steps(text), media_steps=steps(media))


def deployment(name, *, mid=None, cluster=None, ns="serving", replicas=1, **more):
    fields = dict(
        id=uuid.uuid4(), model_name=name, litellm_model_id=mid, cluster_id=cluster, namespace=ns, replicas=replicas,
        validation_state=None, serving_mode="aggregated", legacy_names=False, router=None, router_stack_id=None,
        router_cutover_pending=False, litellm_wanted=False, updated_at=NOW - timedelta(days=1),
    )
    return SimpleNamespace(**fields | more)


def external(name, mid, *, cluster=None, ns="serving"):
    return SimpleNamespace(
        id=uuid.uuid4(), deployment_name=name, model_name=name, litellm_model_id=mid, cluster_id=cluster, namespace=ns
    )


def stack(app, selector, *, cluster=None, ns="serving"):
    values = {"router": {"modelServers": {"matchLabels": selector}}}
    return SimpleNamespace(id=uuid.uuid4(), name=f"router {app}", argo_app_name=app, cluster_id=cluster, namespace=ns,
                           values_snapshot=values, helm_values=values)


def board(lite, *clusters, rules=(), deployments=(), externals=(), stacks=(), now=NOW):
    result = build_board(lite, [c.read() for c in clusters], rules, deployments, externals, stacks, now)
    sent = json.dumps(result)
    assert "routers_down" not in sent and "answered" not in sent  # these are told as problems
    adds_up(result)
    return result


def every_unit(result):
    folded = result["folded"]
    groups = [*result["groups"], *folded["single"]]
    return [u for g in groups for u in g["units"]] + folded["unlinked"] + folded["others"]


def adds_up(result):
    """The bars and what is drawn say the same."""
    used = {}
    units = every_unit(result)
    assert len({u["id"] for u in units}) == len(units)
    for unit in units:
        for pool, n in unit["gpus"].items():
            used[pool] = used.get(pool, 0) + n
    assert used == {p["id"]: p["used"] for p in result["pools"] if p["used"]}


def problems(result):
    return [(p["kind"], p["name"], p["count"]) for p in result["problems"]]


def names(result):
    """The unfolded groups by what is in them."""
    return [
        ([c["name"] for c in g["called"]], [m["name"] for m in g["models"]], [u["name"] for u in g["units"]])
        for g in result["groups"]
    ]


def singles(result):
    return [m["name"] for g in result["folded"]["single"] for m in g["models"]]


# ─── What belongs together ──────────────────────────────────


def test_a_rule_an_alias_and_a_shared_deployment_make_one_group_and_a_fallback_does_not():
    a = Cluster()
    for name, gpus in (("glm", 48), ("glm-long", 56), ("vision", 8), ("qwen", 4), ("embed", 1)):
        a.runs(name, gpus)
    lite = litellm(
        model("glm", at("glm")), model("glm-long", at("glm-long")), model("vision", at("vision")),
        model("qwen", at("qwen")), model("qwen-2", at("qwen")), model("embed", at("embed")),
        aliases={"chat": "qwen"}, glm=["embed"], qwen=["embed"], vision=["embed"],
    )
    result = board(lite, a, rules=[rule("glm", [(24000, "glm"), (None, "glm-long")], [(None, "vision")])])
    assert names(result) == [
        (["glm"], ["glm", "glm-long", "vision"], ["glm", "glm-long", "vision"]),
        (["chat"], ["qwen", "qwen-2"], ["qwen"]),
    ]
    assert singles(result) == ["embed"] and result["problems"] == []
    glm, chat = result["groups"]
    assert glm["called"] == [{
        "name": "glm", "to": None, "fallbacks": [],
        "text": [{"up_to": 24000, "model": "glm"}, {"up_to": None, "model": "glm-long"}],
        "media": [{"up_to": None, "model": "vision"}],
    }]
    assert chat["called"] == [{"name": "chat", "to": "qwen", "text": None, "media": None, "fallbacks": []}]
    assert glm["models"][0]["fallbacks"] == [{"kind": "error", "to": ["embed"]}]
    assert glm["gpus"] == {f"a|{H200}": 112}


def test_rules_that_point_at_each_other_end():
    a = Cluster()
    a.runs("x")
    a.runs("y")
    rules = [rule("x", [(10, "x"), (None, "y")]), rule("y", [(10, "x"), (None, "y")])]
    result = board(litellm(model("x", at("x")), model("y", at("y"))), a, rules=rules)
    assert names(result) == [(["x", "y"], ["x", "y"], ["x", "y"])]


def test_an_alias_that_litellm_also_lists_as_a_model_is_only_a_name():
    a = Cluster()
    a.runs("glm")
    lite = litellm(model("glm", at("glm"), "one"), model("chat", at("glm"), "one"), model("same", at("glm"), "two"),
                   aliases={"chat": "glm", "same": "same"})
    assert names(board(lite, a)) == [(["chat"], ["glm", "same"], ["glm"])]


def test_a_rule_that_calls_an_alias_is_answered_by_the_model_behind_it():
    a = Cluster()
    a.runs("glm")
    a.runs("long")
    lite = litellm(model("glm", at("glm")), model("long", at("long")), aliases={"glm-long": "long"})
    result = board(lite, a, rules=[rule("glm", [(10, "glm"), (None, "glm-long")])])
    assert names(result) == [(["glm", "glm-long"], ["glm", "long"], ["glm", "long"])]
    assert result["groups"][0]["called"][0]["text"][1]["model"] == "long"
    assert result["problems"] == []


def test_a_rule_that_changes_nothing_is_no_tangle():
    a = Cluster()
    a.runs("glm")
    result = board(litellm(model("glm", at("glm"))), a, rules=[rule("gone", [(5, "glm"), (None, "gone")])])
    assert result["groups"] == [] and singles(result) == ["glm"]


# ─── From a model to its deployments ────────────────────────


def test_a_model_is_found_by_its_address_or_by_what_the_portal_wrote_down():
    a = Cluster()
    a.runs("inside")
    a.runs("ingress", host="chat.test")
    a.runs("balanced-dep", service=False)
    a.runs("outside", service=False)
    dep = deployment("balanced", mid="id-balanced", cluster="a")
    lite = litellm(
        model("inside", at("inside")), model("ingress", "https://chat.test/v1"),
        model("balanced", "https://lb.test/v1"), model("outside", "https://lb.test/other"),
        model("nobody", "https://far.test/v1"),
    )
    result = board(lite, a, deployments=[dep], externals=[external("outside", "id-outside", cluster="a")])
    assert singles(result) == ["balanced", "ingress", "inside", "outside"]
    assert result["folded"]["unknown"] == [{"name": "nobody", "addresses": ["https://far.test/v1"]}]
    assert result["problems"] == []
    balanced = result["folded"]["single"][0]["units"][0]
    assert (balanced["name"], balanced["deployment_id"]) == ("balanced", str(dep.id))


def test_a_router_leads_to_the_servers_it_picks_and_prefill_and_decode_are_one():
    a = Cluster()
    pool = {"llm-d.ai/model": "glm"}
    for role, short, ready in (("prefill", "pf", 2), ("decode", "dc", 5)):
        a.runs(f"glm-dep-{short}", ready * 8, labels=pool | {"llm-ops/pd-role": role, "llm-d.ai/role": role},
               ready=ready, desired=ready + 1, service=False, waiting=1)
        a.runs(f"other-{role}", 8, labels={"app": "other", "llm-d.ai/role": role}, service=False)
    a.runs("glm-epp", 0, engine=None, labels={"app": "epp"}, host="glm.test")
    a.serves("other", selector={"app": "other"})
    a.runs("alone-decode", 8, labels={"app": "alone", "llm-d.ai/role": "decode"})
    dep = deployment("glm", cluster="a", serving_mode="pd")
    lite = litellm(model("glm", "http://glm.test/v1"), model("other", at("other")), model("alone", at("alone-decode")))
    result = board(lite, a, deployments=[dep], stacks=[stack("glm", pool, cluster="a")])
    units = {u["name"]: u for u in every_unit(result)}
    assert set(units) == {"glm", "other", "alone-decode"}
    glm = units["glm"]
    assert [(r["role"], r["name"], r["ready"], r["desired"]) for r in glm["roles"]] == [
        ("prefill", "glm-dep-pf", 2, 3), ("decode", "glm-dep-dc", 5, 6)]
    assert (glm["ready"], glm["desired"], glm["gpus"]) == (7, 9, {f"a|{H200}": 56})
    assert glm["waiting"] == {f"a|{H200}": 2} and glm["id"] == "a/serving/glm-dep-dc"
    assert problems(result) == [("waiting", "glm", 2)]
    assert units["alone-decode"]["roles"] == []


def test_a_router_without_a_ready_pod_is_told_for_the_models_behind_it():
    def of(ready, forbidden=(), seen=NOW, service=True):
        a = Cluster(seen=seen)
        a.runs("glm-dep", 8, labels={"m": "glm"}, service=False)
        a.runs("glm-epp", 0, engine=None, labels={"app": "epp"}, ready=ready, desired=1, service=service, crash=1)
        a.ns("serving")["paths"].append(["glm-ing", "glm.test", "/", "Prefix", "glm-epp"])
        a.ns("serving")["unavailable"] = list(forbidden)
        lite = litellm(model("glm", "http://glm.test/v1"), model("glm-lora", "http://glm.test/v1"))
        return board(lite, a, stacks=[stack("glm", {"m": "glm"}, cluster="a")])

    down = of(0)
    problem, = down["problems"]
    assert (problem["kind"], problem["item"], problem["name"], problem["more"], problem["target"]) == (
        "no_router", "model:glm", "glm", 1, "glm-epp")
    assert (problem["level"], problem["models"], problem["clusters"]) == ("stopped", ["glm", "glm-lora"], ["A"])
    assert names(down) == [([], ["glm", "glm-lora"], ["glm-dep"])]
    assert problems(of(0, service=False)) == [("no_router", "glm", 0)]
    for fine in (of(1), of(0, ["Pod"]), of(0, seen=NOW - timedelta(hours=1))):
        assert fine["problems"] == []


def test_a_service_for_one_pod_of_a_set_leads_to_the_set():
    a = Cluster()
    a.runs("ds", 16, kind="StatefulSet", ready=2, service=False)
    a.runs("other", 8, kind="StatefulSet", labels={"app": "ds"}, service=False)
    a.serves("by-name", selector={"statefulset.kubernetes.io/pod-name": "ds-0"})
    a.serves("by-number", selector={"app": "ds", "apps.kubernetes.io/pod-index": "0"})
    result = board(litellm(model("one", at("by-name")), model("two", at("by-number"))), a)
    assert result["problems"] == []
    group, = result["groups"]
    assert {m["name"]: m["units"] for m in group["models"]} == {
        "one": ["a/serving/ds"], "two": ["a/serving/ds", "a/serving/other"]}


def test_owners_with_the_same_name_are_not_confused():
    a = Cluster()
    a.runs("glm", 8, ready=1, labels={"app": "new"}, service=False)
    a.runs("glm", 8, ready=0, desired=1, labels={"app": "old"}, kind="StatefulSet", service=False)
    a.serves("glm", selector={"app": "old"})
    a.runs("lost", 8)
    lost = deployment("lost", mid="id-lost", cluster="a")
    lite = litellm(model("glm", at("glm")), model("lost", "http://lb.test"))
    result = board(lite, a, deployments=[lost])
    assert ("no_ready", "glm", 0) in problems(result)
    unit = next(u for g in result["groups"] for u in g["units"] if u["deployment_id"] == str(lost.id))
    assert unit["gone"] and ("no_ready", "lost", 0) in problems(result)


def test_the_same_address_in_two_clusters_leads_to_both_without_a_warning():
    a, b = Cluster("a", "A"), Cluster("b", "B")
    for cluster in (a, b):
        cluster.runs("glm", host="glm.test")
    result = board(litellm(model("glm", "http://glm.test")), a, b)
    single, = result["folded"]["single"]
    assert [u["cluster"] for u in single["units"]] == ["A", "B"]
    assert single["models"][0]["same_address"] == 2 and result["problems"] == []


def test_a_model_may_be_in_a_cluster_at_a_provider_and_somewhere_else_at_once():
    a = Cluster()
    a.runs("glm", ready=0, desired=1)
    entries = [(at("glm"), "1"), (None, "2", "OpenAI"), ("http://far.test", "3")]
    result = board(litellm(*(model("glm", *entry) for entry in entries)), a)
    single, = result["folded"]["single"]
    assert {k: single["models"][0][k] for k in ("providers", "unknown")} == {"providers": ["OpenAI"], "unknown": 1}
    assert result["problems"] == []  # the others can answer


def test_cloud_models_are_counted_per_provider_unless_something_leads_to_them():
    lite = litellm(
        model("gpt", provider="OpenAI"), model("gpt-mini", provider="OpenAI"), model("claude", provider="Anthropic"),
        model("openai/*", provider="OpenAI"), aliases={"best": "claude", "new": "openai/gpt-6"},
    )
    result = board(lite)
    assert result["folded"]["cloud"] == [{"provider": "OpenAI", "models": ["gpt", "gpt-mini", "openai/*"]}]
    assert names(result) == [(["best"], ["claude"], []), (["new"], ["openai/gpt-6"], [])]
    assert result["groups"][1]["models"][0]["providers"] == ["OpenAI"] and result["problems"] == []
    assert [g["models"][0]["listed"] for g in result["groups"]] == [True, False]


# ─── GPUs ───────────────────────────────────────────────────


def test_a_deployment_with_many_names_is_counted_once_and_long_lists_fold():
    a = Cluster(total=64)
    a.runs("shared", 16)
    lite = litellm(*(model(f"lora-{n:02}", at("shared")) for n in range(50)))
    group, = board(lite, a)["groups"]
    assert group["gpus"] == {f"a|{H200}": 16}
    assert len(group["models"]) == 50 and len(group["folded"]["models"]) == 45
    assert group["folded"]["units"] == []


def test_of_many_deployments_the_small_healthy_ones_fold():
    a = Cluster()
    names_ = [f"d{n}" for n in range(9)]
    for n, name in enumerate(names_):
        a.runs(name, n, **({"crash": 1} if name == "d0" else {}))
    steps = [(n + 1, name) for n, name in enumerate(names_[:4])] + [(None, "d4")]
    lite = litellm(*(model(n, at(n)) for n in names_[:4]), *(model("d4", at(n), n) for n in names_[4:]))
    group, = board(lite, a, rules=[rule("d1", steps)])["groups"]
    assert group["folded"]["units"] == ["a/serving/d1", "a/serving/d2", "a/serving/d3", "a/serving/d4"]
    assert group["folded"]["models"] == []


def test_a_cluster_that_is_read_twice_counts_once():
    a = Cluster("a", "A", uids=["n1", "n2"])
    own = Cluster("default", None, uids=["n2", "n3"])
    for cluster in (a, own):
        cluster.runs("glm", 8, host="glm.test")
    own.runs("proxy", 0, "mine", engine=None)
    dep = deployment("glm", cluster=None)
    a.data["workloads"][0]["name"] = own.data["workloads"][0]["name"] = "glm-dep"
    lite = litellm(model("glm", "http://glm.test"), model("proxied", at("proxy", "mine")))
    result = board(lite, own, a, deployments=[dep])
    assert [(p["id"], p["cluster"], p["used"], p["total"]) for p in result["pools"]] == [(f"a|{H200}", "A", 8, 128)]
    assert result["clusters"] == [{"id": "a", "name": "A"}]
    glm, proxied = result["folded"]["single"]
    assert glm["units"][0]["deployment_id"] == str(dep.id) and glm["models"][0]["same_address"] == 1
    assert proxied["units"][0]["name"] == "proxy"


def test_a_late_reading_of_the_same_cluster_adds_nothing_to_a_fresh_one():
    a = Cluster("a", "A", uids=["n1"], seen=NOW - timedelta(hours=1), error="timeout")
    own = Cluster("default", None, uids=["n1"])
    a.runs("gone", 8, "old")
    own.runs("glm")
    result = board(litellm(model("glm", at("glm"))), a, own)
    assert [u["name"] for u in every_unit(result)] == ["glm"] and result["late"] == []


def test_every_other_gpu_is_in_a_row_of_its_own():
    a = Cluster()
    a.runs("notebook", 2, "lab", engine=None, kind="StatefulSet", crash=3)
    a.runs("web", 0, "shop", engine=None)
    a.runs("unknown-node", 1, "lab", engine=None, pool=f"|{GPU}")
    result = board(litellm(), a)
    assert [(u["name"], u["ns"], u["gpus"]) for u in result["folded"]["others"]] == [
        ("notebook", "lab", {f"a|{H200}": 2}), ("unknown-node", "lab", {f"a||{GPU}": 1})]
    assert result["problems"] == [] and result["groups"] == []
    assert [(p["type"], p["total"], p["used"], p["free"]) for p in result["pools"]] == [
        ("H200", 128, 2, 12), (None, None, 1, None)]


# ─── What to look at ────────────────────────────────────────


def test_a_model_without_a_ready_pod_is_shown_also_when_it_was_put_to_sleep():
    a = Cluster()
    a.runs("asleep", 0, ready=0, desired=0)
    a.runs("starts", 8, ready=0, desired=1)
    a.serves("empty", selector={"app": "nothing"})
    a.runs("p", labels={"m": "pd", "llm-d.ai/role": "prefill"}, service=False)
    a.runs("d", ready=0, labels={"m": "pd", "llm-d.ai/role": "decode"}, service=False)
    a.serves("pd", selector={"m": "pd"})
    a.data["workloads"][-2]["name"], a.data["workloads"][-1]["name"] = "pd-prefill", "pd-decode"
    lite = litellm(
        model("asleep", at("asleep")), model("starts", at("starts")), model("starts-2", at("starts")),
        model("empty", at("empty")), model("pd", at("pd")), model("gone", "http://lb.test"),
    )
    gone = deployment("gone", mid="id-gone", cluster="a", replicas=2)
    result = board(lite, a, deployments=[gone])
    assert [(p["kind"], p["name"], p["more"]) for p in result["problems"]] == [
        ("no_ready", "pd", 0), ("no_ready", "starts", 1), ("no_ready", "asleep", 0), ("no_ready", "empty", 0),
        ("no_ready", "gone", 0),
    ]
    by_name = {m["name"]: g["units"] for g in result["groups"] for m in g["models"]}
    assert by_name["gone"][0] | {"gone": True, "ready": 0, "desired": 2} == by_name["gone"][0]
    assert by_name["empty"][0]["name"] == "empty" and by_name["empty"][0]["desired"] == 0


def test_the_troubles_of_pods_count_only_for_models_and_model_servers():
    a = Cluster()
    a.runs("glm", waiting=2, crash=1, image=1, slow=1)
    a.runs("plain", engine=None, slow=4)
    a.runs("proxy", 0, engine=None, crash=1)
    lite = litellm(model("glm", at("glm")), model("proxied", at("proxy")))
    result = board(lite, a)
    assert problems(result) == [
        ("waiting", "glm", 2), ("crash", "glm", 1), ("crash", "proxy", 1), ("image", "glm", 1), ("slow", "glm", 1),
    ]
    glm = next(u for u in every_unit(result) if u["name"] == "glm")
    assert glm["troubles"][0] == {"kind": "waiting", "count": 2, "pods": [{"name": "glm-0", "message": "said"}]}
    assert singles(result) == []


@pytest.mark.parametrize("change", ["nothing", "service", "record", "outside", "late", "no right", "never read"])
def test_an_address_that_leads_nowhere(change):
    a, b = Cluster("a", "A"), Cluster("b", "B")
    a.ns("models"), b.ns("models")
    base = at("glm", "models")
    records = []
    if change == "service":
        b.runs("glm", ns="models")
    elif change == "record":
        a.runs("other")
        records = [external("other", "id-glm", cluster="a")]
    elif change == "outside":
        base = "http://glm.models/v1"
    elif change == "late":
        b.seen = NOW - timedelta(minutes=4)
    elif change == "no right":
        b.ns("models")["unavailable"] = ["Service"]
    elif change == "never read":
        b.data, b.seen = None, None
    result = board(litellm(model("glm", base)), a, b, externals=records)
    assert problems(result) == ([("dead_address", "glm", 0)] if change == "nothing" else [])
    if change == "nothing":
        assert names(result) == [([], ["glm"], [])] and result["groups"][0]["models"][0]["dead"]


def test_a_name_that_leads_to_a_model_litellm_does_not_have():
    a = Cluster()
    a.runs("glm")
    lite = litellm(
        model("glm", at("glm")), model("azure/*", provider="Azure OpenAI"),
        aliases={"old": "gone", "fine": "azure/gpt-5"}, glm=["qwen", "old", "azure/x", "id-glm"], all=["last"],
        unserved=["whatever"],
    )
    result = board(lite, a, rules=[rule("glm", [(10, "glm"), (None, "glm-long")]), rule("nobody", [(None, "x")])])
    assert [(p["kind"], p["name"], p["target"], p["via"]) for p in result["problems"]] == [
        ("missing_model", "old", "gone", "alias"), ("missing_model", "glm", "glm-long", "rule"),
        ("missing_model", "glm", "qwen", "fallback"), ("missing_model", None, "last", "fallback"),
    ]
    assert result["fallbacks_for_all"] == [{"kind": "error", "to": ["last"]}]
    assert result["problems"][-1]["group"] is None


def test_cells_stand_next_to_what_they_lead_to():
    a = Cluster()
    for name in ("flash", "glm", "long", "qwen", "coder"):
        a.runs(name)
    lite = litellm(
        *(model(n, at(n)) for n in ("flash", "glm", "long", "qwen", "coder")), model("lora", at("qwen")),
        aliases={"all": "lora", "chat": "qwen", "default": "glm", "code": "coder"},
    )
    rules = [
        rule("qwen", [(16000, "qwen"), (None, "long")]), rule("coder", [(16000, "coder"), (None, "long")]),
        rule("glm", [(4000, "flash"), (24000, "glm"), (None, "long")]),
    ]
    group, = board(lite, a, rules=rules)["groups"]
    # The models are drawn as: coder, long; flash, glm, long; qwen, long; and lora, which is in no rule.
    # An alias stands beside the rule that its model is drawn in, and every cell in the middle of what it is linked to.
    assert [c["name"] for c in group["called"]] == ["code", "coder", "glm", "default", "chat", "qwen", "all"]
    assert [u["name"] for u in group["units"]] == ["coder", "flash", "glm", "long", "qwen"]


def test_deployments_of_one_name_stand_in_the_order_of_their_clusters():
    clusters = [Cluster("z", "A"), Cluster("y", "B"), Cluster("x", None)]
    for cluster in clusters:
        cluster.runs("glm", host="glm.test")
    single, = board(litellm(model("glm", "http://glm.test")), *clusters)["folded"]["single"]
    assert [u["cluster"] for u in single["units"]] == [None, "A", "B"]


def test_an_alias_is_followed_once_and_never_lost():
    aliases = {"best": "glm", "chat": "best", "by-id": "id-1"}
    lite = litellm(model("glm", mid="id-1", provider="OpenAI"), aliases=aliases)
    result = board(lite)
    assert [(p["kind"], p["name"], p["target"], p["via"]) for p in result["problems"]] == [
        ("missing_model", "chat", "best", "alias")]
    assert sorted(names(result)) == [(["best", "by-id"], ["glm"], []), (["chat"], [], [])]


def test_a_server_may_be_behind_an_address_nobody_can_follow():
    a = Cluster()
    a.runs("llama")
    known = [model("gpt", provider="OpenAI"), model("typo", at("typo"))]
    assert ("no_name", "llama", 8) in problems(board(litellm(*known), a))
    result = board(litellm(*known, model("balanced", "https://lb.test/v1")), a)
    assert problems(result) == [("dead_address", "typo", 0)]
    assert [u["name"] for u in result["folded"]["unlinked"]] == ["llama"]


def test_a_server_that_is_being_registered_will_have_its_name():
    def of(**more):
        a = Cluster()
        a.runs("glm-dep", 8)
        dep = deployment("glm", cluster="a", **more)
        return problems(board(litellm(model("gpt", provider="OpenAI")), a, deployments=[dep]))

    nameless = [("no_name", "glm", 8)]
    assert of() == nameless
    assert of(litellm_wanted=True) == []
    # Registered after LiteLLM was read, or its entry was removed there since.
    assert of(litellm_wanted=True, mid="id-new", updated_at=NOW) == []
    assert of(litellm_wanted=True, mid="id-lost") == nameless


def test_a_model_server_nobody_can_call():
    a = Cluster()
    a.runs("old-llama", 8)
    a.runs("idle", 0, ready=0, desired=0)
    a.runs("starting", 8, ready=0, desired=1)
    a.runs("tried-dep", 8)
    a.runs("bench", 8, labels={"app": "llmops-bench-serving"})
    a.runs("clone", 8, labels={"llm-ops/managed-by": "llm-ops-portal"})
    a.runs("behind", 8, "routed")
    a.runs("nginx", 0, "routed", engine=None)
    a.runs("behind-2", 8, "external-name")
    a.serves("elsewhere", "external-name")
    a.runs("dark", 8, "forbidden")
    a.ns("forbidden")["unavailable"] = ["Ingress"]
    lite = litellm(model("routed", at("nginx", "routed")), model("elsewhere", at("elsewhere", "external-name")))
    a.runs("over-dep", 8, labels={"llm-ops/managed-by": "llm-ops-portal"})
    tried = [deployment("tried", cluster="a", validation_state="candidate"),
             deployment("over", cluster="a", validation_state="retired")]
    result = board(lite, a, deployments=tried)
    assert [(p["kind"], p["name"], p["count"]) for p in result["problems"]] == [("no_name", "old-llama", 8)]
    assert names(result) == [([], [], ["old-llama"])]
    assert {u["name"] for u in result["folded"]["unlinked"]} == {
        "idle", "starting", "tried", "bench", "clone", "behind", "behind-2", "dark", "over-dep"}
    # "clone" may belong to another portal.
    assert {u["name"] for u in result["folded"]["unlinked"] if u["temporary"]} == {"tried", "bench", "over-dep"}
    assert singles(result) == ["elsewhere", "routed"]


# ─── Sources that are not there ─────────────────────────────


def test_a_cluster_that_is_late_is_named_and_nothing_in_it_is_a_problem():
    a, b = Cluster("a", "A"), Cluster("b", "B", seen=NOW - timedelta(minutes=4), error="HTTP 401")
    a.runs("glm")
    b.runs("down", ready=0, desired=1, crash=1)
    b.runs("nameless")
    result = board(litellm(model("glm", at("glm")), model("down", at("down"))), a, b)
    assert result["problems"] == [] and result["groups"] == []
    assert result["late"] == [
        {"source": "b", "name": "B", "seen_at": (NOW - timedelta(minutes=4)).isoformat(), "error": "HTTP 401"}]
    assert {u["name"]: u["late"] for u in every_unit(result)} == {"glm": False, "down": True, "nameless": True}
    assert [(p["cluster"], p["late"]) for p in result["pools"]] == [("A", False), ("B", True)]
    assert result["read_at"] == NOW.isoformat()


def test_without_litellm_the_servers_are_still_there_and_nobody_says_they_have_no_name():
    a = Cluster()
    a.runs("glm", crash=1)
    a.runs("qwen")
    never = Read("litellm", None, None, "HTTP 503", None)
    result = board(never, a, rules=[rule("glm", [(1, "glm"), (None, "x")])])
    assert problems(result) == [("crash", "glm", 1)]
    assert [u["name"] for u in result["folded"]["unlinked"]] == ["qwen"]
    assert result["late"] == [{"source": "litellm", "name": None, "seen_at": None, "error": "HTTP 503"}]

    old = litellm(model("glm", at("nowhere")), aliases={"x": "gone"}, seen=NOW - timedelta(minutes=9))
    result = board(old, a)
    assert problems(result) == [("crash", "glm", 1)]


def test_what_the_portal_knows_of_a_cluster_that_was_never_read():
    b = Cluster("b", "B")
    b.data, b.seen, b.error = None, None, "timeout"
    dep = deployment("glm", mid="id-glm", cluster="b", replicas=2)
    result = board(litellm(model("glm", "http://glm.test")), b, deployments=[dep])
    unit = result["folded"]["single"][0]["units"][0]
    assert (unit["name"], unit["cluster"], unit["ready"], unit["desired"], unit["late"]) == ("glm", "B", None, 2, True)
    assert result["problems"] == [] and result["pools"] == []


def test_before_the_first_reading():
    result = build_board(Read("litellm", None, None, None, None), [], [], [], [], [], NOW)
    assert result["late"] == [{"source": "litellm", "name": None, "seen_at": None, "error": None}]
    assert result["read_at"] is None and result["groups"] == [] and result["folded"]["single"] == []


def test_where_only_some_namespaces_can_be_seen_nothing_is_said_about_what_is_left():
    a = Cluster(partial=True)
    a.data["pools"][0] |= {"free": None, "most_free": None, "unusable": None}
    a.runs("glm")
    pool, = board(litellm(model("glm", at("glm"))), a)["pools"]
    assert (pool["partial"], pool["used"], pool["total"], pool["free"]) == (True, 8, 128, None)


# ─── Order ──────────────────────────────────────────────────


def test_what_holds_the_most_gpus_is_on_top():
    a = Cluster()
    for name, gpus in (("small", 1), ("big", 32), ("b-same", 8), ("a-same", 8)):
        a.runs(name, gpus)
    lite = litellm(*(model(n, at(n)) for n in ("small", "big", "b-same", "a-same")),
                   aliases={"s": "small", "b": "big", "x": "b-same", "y": "a-same"})
    assert [g["id"] for g in board(lite, a)["groups"]] == ["b", "x", "y", "s"]


# ─── How busy the GPUs are ──────────────────────────────────

NOTHING = {"kv": None, "running": None, "waiting": None, "rpm": None}


def usage_of(result, name):
    return next(u["usage"] for u in every_unit(result) if u["name"] == name)


def idle(result):
    return [(line["name"], line["gpus"], line["note"]) for line in result["idle"]]


def test_a_deployment_tells_how_busy_its_gpus_are():
    a, a100 = Cluster(), f"A100|{GPU}"
    a.runs("glm", 8)
    a.data["workloads"][0]["gpus"][a100] = 4
    a.uses("glm", {H200: [0.5, 8], a100: [0.2, 2]}, {H200: 0.9, a100: 0.3, "Old|gpu": 1.0},
           kv=(0.4, 0.8), running=(3, 9), waiting=(0, 2), rpm=(60, 100))
    a.runs("quiet", 8)
    a.uses("quiet")
    a.runs("unheard", 8)
    result = board(litellm(model("glm", at("glm"))), a)
    pools = {f"a|{H200}": {"now": 0.5, "known": 8, "high": 0.9}, f"a|{a100}": {"now": 0.2, "known": 2, "high": 0.3}}
    now, high = {"kv": 0.4, "running": 3, "waiting": 0, "rpm": 60}, {"kv": 0.8, "running": 9, "waiting": 2, "rpm": 100}
    assert usage_of(result, "glm") == {
        "now": now, "pools": pools, "parts": [{"role": None, "now": now, "high": high, "pools": pools}]}
    assert usage_of(result, "quiet") is None and usage_of(result, "unheard") is None
    assert result["usage"] == [
        {"cluster_id": "a", "name": "A", "state": "read", "seen_at": NOW.isoformat(), "error": None, "days": 7}]


def test_prefill_and_decode_tell_apart_what_must_not_be_added():
    a = Cluster()
    for role, gpus in (("prefill", 8), ("decode", 24)):
        a.runs(f"pd-{role}", gpus, labels={"m": "pd", "llm-d.ai/role": role}, service=False)
    a.uses("pd-prefill", {H200: [0.8, 8]}, {H200: 0.95}, kv=(0.7, 0.8), running=(2, 5), waiting=(1, 4), rpm=(50, 90))
    a.uses("pd-decode", {H200: [0.4, 24]}, {H200: 0.6}, kv=(0.3, 0.9), running=(6, 7), waiting=(2, 3), rpm=(48, 91))
    usage = usage_of(board(litellm(), a), "pd")
    assert usage["now"] == {"kv": 0.7, "running": 6, "waiting": 3, "rpm": 48}
    assert usage["pools"] == {f"a|{H200}": {"now": 0.5, "known": 32, "high": 0.95}}
    assert [(p["role"], p["now"]["rpm"], p["high"]["rpm"], p["pools"][f"a|{H200}"]) for p in usage["parts"]] == [
        ("prefill", 50, 90, {"now": 0.8, "known": 8, "high": 0.95}),
        ("decode", 48, 91, {"now": 0.4, "known": 24, "high": 0.6}),
    ]
    # Prefill has no number of its own there. That of Decode is still right.
    a.uses("pd-prefill")
    usage = usage_of(board(litellm(), a), "pd")
    assert usage["now"] == {"kv": 0.3, "running": 6, "waiting": 2, "rpm": 48}
    assert usage["pools"] == {f"a|{H200}": {"now": 0.4, "known": 24, "high": 0.6}}


def test_a_deployment_that_shrank_since_is_not_known_better_than_it_is_large():
    a = Cluster()
    a.runs("glm", 8)
    a.uses("glm", {H200: [0.5, 16]}, {H200: 0.9}, idle={H200: 16})
    a.runs("moved", 4)
    a.uses("moved", {"A100": [0.5, 4]}, {"A100": 0.9}, idle={"A100": 4}, rpm=(5, 9))  # GPUs that it has left
    result = board(litellm(), a)
    assert usage_of(result, "glm")["pools"] == {f"a|{H200}": {"now": 0.5, "known": 8, "high": 0.9}}
    assert usage_of(result, "moved")["pools"] == {} and usage_of(result, "moved")["now"]["rpm"] == 5
    assert [(line["name"], line["pool"], line["gpus"]) for line in result["idle"]] == [("glm", f"a|{H200}", 8)]


def test_what_was_only_known_before_is_still_told():
    """A model whose pods are gone for now, or whose exporter is."""
    a = Cluster()
    a.runs("glm", 8)
    a.uses("glm", {}, {H200: 0.9}, rpm=(None, 40))
    a.usage["workloads"]["serving/Deployment/glm"]["now"] = None
    usage = usage_of(board(litellm(), a), "glm")
    assert usage["now"] == NOTHING and usage["parts"][0]["high"]["rpm"] == 40
    assert usage["pools"] == {f"a|{H200}": {"now": None, "known": 0, "high": 0.9}}


def test_requests_that_wait_for_room_are_something_to_look_at():
    a = Cluster()
    a.runs("glm", crash=1)
    a.uses("glm", {H200: [0.9, 8]}, stuck=3)
    a.runs("fine")
    a.uses("fine", {H200: [0.9, 8]}, waiting=(4, 4))
    a.runs("down", ready=0, desired=1)
    for role, stuck in (("prefill", 1), ("decode", 2)):
        a.runs(f"pd-{role}", labels={"m": "pd", "llm-d.ai/role": role}, service=False)
        a.uses(f"pd-{role}", stuck=stuck)
    a.serves("pd", selector={"m": "pd"})
    result = board(litellm(*(model(n, at(n)) for n in ("glm", "fine", "down", "pd"))), a)
    assert problems(result) == [("no_ready", "down", 0), ("queue", "pd", 3), ("queue", "glm", 3), ("crash", "glm", 1)]
    assert singles(result) == ["fine"]


def test_what_never_answers_comes_before_what_is_slow_and_a_missing_spare_after_it():
    a = Cluster()
    a.runs("glm", crash=1)
    a.uses("glm", {H200: [0.9, 8]}, stuck=3)
    a.runs("down", ready=0, desired=1)
    a.ns("models")
    lite = litellm(
        model("glm", at("glm")), model("down", at("down")), model("lost", at("lost", "models")),
        aliases={"old": "gone"}, glm=["nowhere"],
    )
    told = [(p["kind"], p["name"], p["via"]) for p in board(lite, a)["problems"]]
    assert told == [
        ("no_ready", "down", None), ("dead_address", "lost", None), ("missing_model", "old", "alias"),
        ("queue", "glm", None), ("crash", "glm", None), ("missing_model", "glm", "fallback"),
    ]


def test_only_what_nobody_answers_is_told_as_stopped():
    """The gateway passes over a row whose model is gone, and LiteLLM asks at every address of a model."""
    a, b = Cluster("a", "A"), Cluster("b", "B")
    a.runs("glm", crash=1)
    a.uses("glm", {H200: [0.9, 8]}, stuck=1)
    b.runs("idle")
    a.ns("models"), b.ns("models"), b.ns("serving")
    lite = litellm(model("glm", at("glm")), model("glm", LOST), model("lost", LOST), aliases={"old": "gone"})
    result = board(lite, a, b, rules=[rule("glm", [(10, "glm"), (None, "gone-too")])])
    assert [(p["level"], p["kind"], p["name"]) for p in result["problems"]] == [
        ("stopped", "dead_address", "lost"), ("stopped", "missing_model", "old"), ("worse", "dead_address", "glm"),
        ("worse", "queue", "glm"), ("worse", "crash", "glm"), ("worse", "missing_model", "glm"),
        ("spare", "no_name", "idle"),
    ]


LOST = at("lost", "models")


@pytest.mark.parametrize("other, level", [
    (dict(base=LOST), "stopped"), (dict(base=at("asleep")), "stopped"), (dict(base=at("glm")), "worse"),
    (dict(base=LOST, mid="recorded"), "worse"), (dict(base="https://far.example/v1"), "worse"),
    (dict(provider="OpenAI"), "worse"), (dict(base=LOST, provider="External API"), "worse"),
])
@pytest.mark.parametrize("order", [1, -1])
def test_a_dead_address_stops_a_model_unless_another_one_may_answer(other, level, order):
    a = Cluster()
    a.runs("glm"), a.runs("asleep", ready=0, desired=0), a.ns("models")
    entries = [model("chat", LOST), model("chat", **{"mid": "other"} | other)][::order]
    entries.append(model("chat", at("asleep"), "never"))
    dep = external("glm", "recorded", cluster="a")
    problem, = [p for p in board(litellm(*entries), a, externals=[dep])["problems"] if p["kind"] == "dead_address"]
    assert problem["level"] == level


@pytest.mark.parametrize("other, level", [(1, "worse"), (0, "stopped")])
def test_a_router_that_is_down_in_one_of_two_clusters_stops_nobody_as_long_as_the_other_one_answers(other, level):
    clusters = [Cluster("a", "A"), Cluster("b", "B")]
    for cluster, ready in zip(clusters, (0, 1), strict=True):
        cluster.runs("glm-dep", labels={"m": "glm"}, service=False, ready=other if ready else 1, desired=1)
        cluster.runs("glm-epp", 0, engine=None, labels={"app": "epp"}, ready=ready, desired=1)
        cluster.ns("serving")["paths"].append(["glm-ing", "glm.test", "/", "Prefix", "glm-epp"])
    stacks = [stack("glm", {"m": "glm"}, cluster=cluster.source) for cluster in clusters]
    problem, = board(litellm(model("glm", "http://glm.test/v1")), *clusters, stacks=stacks)["problems"]
    assert (problem["kind"], problem["level"], problem["clusters"]) == ("no_router", level, ["A"])


def test_a_router_that_is_down_stops_as_soon_as_one_of_its_models_has_nobody_else():
    a = Cluster()
    a.runs("glm-dep", labels={"m": "glm"}, service=False)
    a.runs("glm-epp", 0, engine=None, labels={"app": "epp"}, ready=0, desired=1)
    lite = litellm(model("glm", at("glm-epp")), model("lora", at("glm-epp")), model("glm", provider="OpenAI"))
    problem, = board(lite, a, stacks=[stack("glm", {"m": "glm"}, cluster="a")])["problems"]
    assert (problem["kind"], problem["level"], problem["models"]) == ("no_router", "stopped", ["glm", "lora"])


def test_a_problem_tells_all_the_models_and_clusters_it_is_about():
    clusters = [Cluster("a", "A"), Cluster("b", None)]
    for cluster in clusters:
        cluster.runs("glm", ready=0, desired=1, host="glm.test", crash=1)
    lite = litellm(model("glm", "http://glm.test"), model("lora", "http://glm.test"), aliases={"chat": "lora"})
    down, *crashes = board(lite, *clusters)["problems"]
    assert (down["kind"], down["more"], down["models"]) == ("no_ready", 1, ["glm", "lora"])
    assert down["clusters"] == [None, "A"]
    assert [(p["kind"], p["models"], p["clusters"]) for p in crashes] == [("crash", [], [None]), ("crash", [], ["A"])]


def test_a_wrong_rule_belongs_to_the_name_that_has_it():
    lite = litellm(*(model(name, provider="OpenAI") for name in ("glm", "qwen", "long")), glm=["y"])
    result = board(lite, rules=[rule("glm", [(10, "long"), (None, "x")]), rule("qwen", [(None, "x")])])
    # Of the second rule nothing is left to draw: qwen answers everything. A fallback belongs to the model.
    assert {(p["target"], p["item"]) for p in result["problems"]} == {
        ("x", "called:glm"), ("x", "model:qwen"), ("y", "model:glm"),
    }


def test_gpus_that_were_hardly_used_are_told_the_most_first():
    a = Cluster()
    for name, gpus in (("spare", 16), ("glm", 8), ("busy", 8), ("lost", 4), ("half-known", 2)):
        a.runs(name, gpus)
        a.uses(name, {H200: [0, gpus]}, {H200: 0.02}, rpm=(0, 3), idle=None if name == "busy" else {H200: gpus})
    a.runs("notebook", 32, "lab", engine=None, kind="StatefulSet")
    a.uses("notebook", {H200: [0, 32]}, {H200: 0.01}, ns="lab", kind="StatefulSet", idle={H200: 24})
    a.runs("dark", 1, "forbidden")
    a.uses("dark", ns="forbidden", rpm=(0, 0), idle={H200: 1})
    a.ns("forbidden")["unavailable"] = ["Ingress"]
    lite = litellm(*(model(n, at(n)) for n in ("spare", "glm", "busy", "half-known")), glm=["spare"])
    result = board(lite, a)
    assert idle(result) == [
        ("notebook", 24, None), ("spare", 16, "fallback"), ("glm", 8, None), ("lost", 4, "no_name"),
        ("half-known", 2, None), ("dark", 1, "unlinked"),
    ]
    first, second = result["idle"][:2]
    assert first == {"unit": "a/lab/notebook", "group": None, "name": "notebook", "ns": "lab", "pool": f"a|{H200}",
                     "gpus": 24, "util": 0.01, "rpm": None, "note": None}
    assert (second["unit"], second["group"], second["util"], second["rpm"]) == ("a/serving/spare", "spare", 0.02, 3)
    assert result["idle"][5]["group"] == "a/forbidden/dark" and result["idle"][5]["util"] is None
    # It is nothing urgent: what is idle does not unfold its group.
    assert singles(result) == ["spare", "busy", "glm", "half-known"]


def test_a_fallback_of_all_models_and_one_that_is_called_by_an_alias_are_spare_too():
    a = Cluster()
    for name in ("one", "two"):
        a.runs(name)
        a.uses(name, idle={H200: 8}, rpm=(0, 0))
    lite = litellm(model("one", at("one")), model("two", at("two")), aliases={"spare": "two"}, all=["one", "spare"])
    assert idle(board(lite, a)) == [("one", 8, "fallback"), ("two", 8, "fallback")]


def test_only_what_answers_for_the_spare_model_is_spare():
    """A rule brings both into one group."""
    a = Cluster()
    for name in ("glm", "glm-long"):
        a.runs(name)
        a.uses(name, idle={H200: 8}, rpm=(0, 0))
    lite = litellm(model("glm", at("glm")), model("glm-long", at("glm-long")), model("qwen"), qwen=["glm-long"])
    result = board(lite, a, rules=[rule("glm", [(4000, "glm"), (None, "glm-long")])])
    assert idle(result) == [("glm", 8, None), ("glm-long", 8, "fallback")]


def test_a_pair_is_idle_only_when_both_are():
    a = Cluster()
    for role, gpus in (("prefill", 8), ("decode", 16)):
        a.runs(f"pd-{role}", gpus, labels={"m": "pd", "llm-d.ai/role": role}, service=False)
        a.uses(f"pd-{role}", {H200: [0, gpus]}, {H200: gpus / 1000}, rpm=(0, gpus / 8), idle={H200: gpus})
    line, = board(litellm(), a)["idle"]
    assert (line["name"], line["gpus"], line["util"], line["rpm"]) == ("pd", 24, 0.016, 2)
    a.usage["workloads"]["serving/Deployment/pd-prefill"]["idle"] = None
    assert board(litellm(), a)["idle"] == []


@pytest.mark.parametrize("change, state", [
    ({"usage_seen": NOW - timedelta(minutes=2), "usage_error": "timeout"}, "read"),
    ({"usage_seen": NOW - timedelta(minutes=4)}, "late"),
    ({"usage_seen": NOW - timedelta(minutes=4), "usage_error": "HTTP 503"}, "late"),
    ({"usage_seen": None, "usage": None, "usage_error": "timeout"}, "late"),
    ({"usage_seen": NOW - timedelta(minutes=4), "usage_error": "settings"}, "settings"),
    ({"usage_seen": None, "usage": None, "usage_error": "not_connected"}, "none"),
    ({"usage_seen": None, "usage": None}, None),
    ({"seen": NOW - timedelta(minutes=4)}, None),  # the cluster itself is named
])
def test_old_values_are_not_shown_as_those_of_now(change, state):
    a = Cluster()
    a.runs("glm")
    a.uses("glm", {H200: [0.9, 8]}, stuck=1, idle={H200: 8})
    for name, value in change.items():
        setattr(a, name, value)
    result = board(litellm(model("glm", at("glm"))), a)
    assert [(one["state"], one["error"], one["days"]) for one in result["usage"]] == (
        [(state, a.usage_error, 7 if state == "read" else None)] if state else [])
    fresh = state == "read"
    assert (usage_of(result, "glm") is not None, problems(result), idle(result)) == (
        fresh, [("queue", "glm", 1)] if fresh else [], [("glm", 8, None)] if fresh else [])
    assert result["pools"][0]["used"] == 8


def test_of_a_cluster_that_is_registered_twice_the_side_with_prometheus_tells():
    """Each side may have its own names for the GPUs, and here only one looks into all namespaces."""
    a, b = Cluster("a", "A", uids=["n1"]), Cluster("b", "B", uids=["n1"], partial=True)
    named = f"H200-SXM|{GPU}"
    a.runs("glm", 8)
    a.runs("only-a", 8, "elsewhere")
    b.runs("glm", 8, pool=named)
    a.usage_error = "not_connected"
    b.uses("glm", {named: [0.7, 8]}, {named: 0.9}, idle={named: 8})
    result = board(litellm(model("glm", at("glm"))), a, b)
    assert usage_of(result, "glm")["pools"] == {f"a|{H200}": {"now": 0.7, "known": 8, "high": 0.9}}
    assert result["idle"][0]["pool"] == f"a|{H200}" and usage_of(result, "only-a") is None
    assert [(one["cluster_id"], one["name"], one["state"]) for one in result["usage"]] == [("a", "A", "read")]

    a.uses("glm", {H200: [0.2, 8]})  # both: the side that the rest is from
    assert usage_of(board(litellm(), a, b), "glm")["pools"][f"a|{H200}"]["now"] == 0.2
    a.usage_seen = NOW - timedelta(minutes=9)
    assert usage_of(board(litellm(), a, b), "glm")["pools"][f"a|{H200}"]["now"] == 0.7

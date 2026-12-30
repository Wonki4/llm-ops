"""The worker's reading for the board: once a minute per source, whatever fails, and without anything secret."""

import asyncio
import json
import logging
import os
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.clients.litellm import LiteLLMClient
from app.config import settings
from app.db.models.custom_board_source import CustomBoardSource as Source
from app.db.models.custom_board_usage_day import CustomBoardUsageDay as UsageDay
from app.db.models.custom_external_serving import CustomExternalServing
from app.db.models.custom_gpu_profile import CustomGpuProfile
from app.db.models.custom_k8s_cluster import CustomK8sCluster as Cluster
from app.jobs import read_board_sources as job
from app.services import crypto
from tests.played_cluster import GPU, PlayedCluster
from tests.played_prometheus import PlayedPrometheus

SECRET = "secret-value"


def entry(name, mid, base=None, model=None, **params):
    params = {"model": model or f"hosted_vllm/{name}", "api_base": base, "api_key": SECRET} | params
    return {"model_name": name, "litellm_params": params, "model_info": {"id": mid}}


class PlayedLiteLLM:
    def __init__(self):
        self.models = [entry("glm", "id-1", f"http://glm.models.svc/v1?key={SECRET}")]
        self.router = {"model_group_alias": None, "fallbacks": [], "redis_password": SECRET}
        self.status = {}
        self.asked = []

    def __call__(self, request):
        path = request.url.path
        self.asked.append(path)
        if status := self.status.get(path):
            return httpx.Response(status, json={"error": SECRET})
        if path == "/model/info":
            return httpx.Response(200, json={"data": self.models})
        return httpx.Response(200, json={"fields": [], "current_values": self.router})


@pytest.fixture
async def sessions(monkeypatch):
    """What the job commits is seen by others, so it needs a database of its own. It is left as it was."""
    url = os.environ.get("RATE_LIMIT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set RATE_LIMIT_TEST_DATABASE_URL to a throwaway PostgreSQL")
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(job, "async_session_factory", factory)

    async def empty():
        async with factory() as db:
            for model in (Source, UsageDay, CustomExternalServing, CustomGpuProfile, Cluster):
                await db.execute(delete(model))
            await db.commit()

    await empty()
    yield factory
    await empty()
    await engine.dispose()


@pytest.fixture
def litellm(monkeypatch):
    played = PlayedLiteLLM()
    transport = httpx.MockTransport(played)
    monkeypatch.setattr(
        LiteLLMClient, "_client", lambda self: httpx.AsyncClient(transport=transport, base_url="http://litellm")
    )
    monkeypatch.setattr(settings, "kubeconfig_path", "")
    monkeypatch.setattr(settings, "prometheus_url", "")
    return played


@pytest.fixture
async def clusters(sessions, litellm, monkeypatch):
    """Registers played clusters by name."""
    played, running = {}, []
    monkeypatch.setattr(job, "_client_of", lambda row: played[row.name if row else "default"].client())

    async def add(name, **fields):
        played[name] = PlayedCluster()
        context = played[name].running()
        await context.__aenter__()
        running.append(context)
        if name != "default":
            async with sessions() as db:
                row = Cluster(name=name, context=name, kubeconfig_encrypted="x", namespace="serving", **fields)
                db.add(row)
                await db.commit()
                played[name].id = row.id
        return played[name]

    yield add
    for context in running:
        await context.__aexit__(None, None, None)


async def stored(sessions):
    async with sessions() as db:
        return {row.source: row for row in await db.scalars(select(Source))}


async def later(sessions, seconds=60):
    async with sessions() as db:
        await db.execute(update(Source).values(tried_at=Source.tried_at - timedelta(seconds=seconds)))
        await db.commit()


# ─── LiteLLM ────────────────────────────────────────────────


async def test_of_litellm_only_names_addresses_and_providers_are_kept(sessions, litellm, caplog):
    caplog.set_level(logging.DEBUG)
    litellm.models += [
        entry("gpt", "id-2", model="openai/gpt-5"),
        entry("outside", "id-3", "https://10.0.0.9:8000/v1", "openai/outside"),
        entry("hidden", "id-4", "os.environ/BASE"),
        {"model_name": "no-id", "litellm_params": {}, "model_info": {}},
    ]
    await job.read_once()
    row = (await stored(sessions))["litellm"]
    assert row.data["models"] == [
        {"name": "glm", "id": "id-1", "base": "http://glm.models.svc/v1", "provider": None},
        {"name": "gpt", "id": "id-2", "base": None, "provider": "OpenAI"},
        {"name": "outside", "id": "id-3", "base": "https://10.0.0.9:8000/v1", "provider": None},
        {"name": "hidden", "id": "id-4", "base": None, "provider": None},
    ]
    assert row.error is None and datetime.now(UTC) - row.seen_at < timedelta(seconds=30)
    assert SECRET not in json.dumps(row.data) and SECRET not in caplog.text


async def test_aliases_and_fallbacks_in_every_form_litellm_has(sessions, litellm):
    litellm.router |= {
        "model_group_alias": {"a": "glm", "b": {"model": "glm", "hidden": True}, "c": None},
        "fallbacks": [{"glm": ["qwen", {"model": "gpt", "temperature": 0}]}, {"*": ["gpt"]}, "last"],
        "context_window_fallbacks": [{"glm": ["glm-long"]}],
        "content_policy_fallbacks": None,
        "default_litellm_params": {"api_key": SECRET},
    }
    await job.read_once()
    data = (await stored(sessions))["litellm"].data
    assert data["aliases"] == {"a": "glm", "b": "glm"}
    assert data["fallbacks"] == [
        {"kind": "error", "from": "glm", "to": ["qwen", "gpt"]},
        {"kind": "error", "from": "*", "to": ["gpt"]},
        {"kind": "error", "from": "*", "to": ["last"]},
        {"kind": "context", "from": "glm", "to": ["glm-long"]},
    ]
    assert SECRET not in json.dumps(data)


async def test_an_old_litellm_that_has_no_settings_to_tell_still_has_models(sessions, litellm, caplog):
    litellm.status["/router/settings"] = 404
    await job.read_once()
    row = (await stored(sessions))["litellm"]
    assert len(row.data["models"]) == 1 and row.data["aliases"] == {} and row.data["fallbacks"] == []
    assert row.error is None and SECRET not in caplog.text


async def test_when_the_settings_fail_the_aliases_stay(sessions, litellm):
    litellm.router["model_group_alias"] = {"chat": "glm"}
    await job.read_once()
    await later(sessions)
    litellm.status["/router/settings"] = 500
    await job.read_once()
    row = (await stored(sessions))["litellm"]
    assert row.data["aliases"] == {"chat": "glm"} and row.error == "HTTP 500"


# ─── Clusters ───────────────────────────────────────────────


async def test_every_cluster_is_read_where_the_portal_and_litellm_look(sessions, litellm, clusters, monkeypatch):
    a, own = await clusters("a", gpu_label_key="gpu"), await clusters("default")
    monkeypatch.setattr(settings, "kubeconfig_path", "/somewhere")
    async with sessions() as db:
        common = dict(model_name="m", api_base="http://x", litellm_model_id="i")
        db.add(CustomExternalServing(cluster_id=a.id, namespace="team", deployment_name="x", **common))
        db.add(CustomExternalServing(cluster_id=None, namespace="mine", deployment_name="y", **common))
        db.add(CustomGpuProfile(cluster_id=a.id, name="H200", label_value="nv-h200", gpu_resource_key="nv/gpu"))
        await db.commit()
    a.node("n", label=None, gpu="nv-h200", resource="nv/gpu")
    own.node("n", label="A100")
    await job.read_once()  # says that LiteLLM calls something in "models"
    await later(sessions)
    await job.read_once()
    rows = await stored(sessions)
    assert set(rows) == {"litellm", "default", str(a.id)}
    assert set(rows[str(a.id)].data["namespaces"]) == {"serving", "team", "models"}
    assert set(rows["default"].data["namespaces"]) == {settings.k8s_default_namespace, "mine", "models"}
    assert [(p["type"], p["resource"], p["total"]) for p in rows[str(a.id)].data["pools"]] == [("H200", "nv/gpu", 8)]
    assert [p["type"] for p in rows["default"].data["pools"]] == ["A100"]


async def test_one_source_is_read_once_a_minute_by_all_workers(sessions, litellm, clusters):
    a = await clusters("a")
    await asyncio.gather(job.read_once(), job.read_once(), job.read_once())
    await job.read_once()
    assert litellm.asked.count("/model/info") == 1
    assert [kind for kind, _, _ in a.asked].count("nodes") == 1
    await later(sessions)
    await job.read_once()
    assert litellm.asked.count("/model/info") == 2


async def test_what_fails_or_is_slow_keeps_its_data(sessions, litellm, clusters, monkeypatch, caplog):
    slow, broken, good = [await clusters(name) for name in ("slow", "broken", "good")]
    for played in (slow, broken, good):
        played.node("n")
    await job.read_once()
    before = await stored(sessions)
    await later(sessions)
    monkeypatch.setattr(job, "_PATIENCE", 0.5)
    slow.wait, broken.broken, litellm.status = 5, {"nodes": 401}, {"/model/info": 503}
    good.node("m")
    started = asyncio.get_running_loop().time()
    await job.read_once()
    assert asyncio.get_running_loop().time() - started < 2
    after = await stored(sessions)
    errors = {"litellm": "HTTP 503", str(slow.id): "timeout", str(broken.id): "HTTP 401"}
    for source, error in errors.items():
        assert after[source].error == error
        assert after[source].data == before[source].data and after[source].seen_at == before[source].seen_at
    assert after[str(good.id)].error is None and after[str(good.id)].data["pools"][0]["total"] == 16
    assert SECRET not in caplog.text


async def test_answers_that_come_slowly_hold_up_only_their_own_cluster(sessions, litellm, clusters, monkeypatch):
    slow = [await clusters(f"slow-{n}") for n in range(3)]
    good = await clusters("good")
    for played in (*slow, good):
        played.node("n")
    for played in slow:
        played.drip = 5
    good.wait = 0.1  # the others are on their way
    monkeypatch.setattr(job, "_PATIENCE", 1)
    await job.read_once()
    rows = await stored(sessions)
    assert [rows[str(played.id)].error for played in (*slow, good)] == ["timeout"] * 3 + [None]


async def test_the_row_of_a_removed_cluster_goes_and_does_not_come_back(sessions, litellm, clusters):
    a = await clusters("a")
    await job.read_once()
    assert str(a.id) in await stored(sessions)
    a.wait = 0.5
    a.asked.clear()
    await later(sessions)
    turn = asyncio.create_task(job.read_once())
    async with asyncio.timeout(10):
        while not a.asked:  # its row is there again as soon as the reading has begun
            await asyncio.sleep(0.01)
    async with sessions() as db:
        await db.execute(delete(Cluster))
        await db.execute(delete(Source).where(Source.source == str(a.id)))  # what the next turn does
        await db.commit()
    await turn
    assert set(await stored(sessions)) == {"litellm"}
    async with sessions() as db:
        await db.execute(text("INSERT INTO custom_board_source (source) VALUES (:s)"), {"s": str(uuid.uuid4())})
        await db.commit()
    await job.read_once()
    assert set(await stored(sessions)) == {"litellm"}


async def test_credentials_that_cannot_be_read_concern_one_cluster(sessions, litellm, clusters, monkeypatch):
    a, b = await clusters("a"), await clusters("b")
    client = job._client_of

    def of(row):
        if row.name == "a":
            raise ValueError(f"cannot decrypt {SECRET}")
        return client(row)

    monkeypatch.setattr(job, "_client_of", of)
    await job.read_once()
    rows = await stored(sessions)
    assert rows[str(a.id)].error == "ValueError" and rows[str(a.id)].seen_at is None
    assert rows[str(b.id)].error is None


# ─── How busy the GPUs are ──────────────────────────────────

H200 = f"H200|{GPU}"
WHERE = "http://prometheus.example"


@pytest.fixture
def prometheus(monkeypatch):
    played = PlayedPrometheus()
    monkeypatch.setattr(job, "_http", played.client)
    return played


async def serving(clusters, name="a", **fields):
    """A cluster with a server on two nodes, connected with the Prometheus."""
    cluster = await clusters(name, **{"prometheus_url": WHERE} | fields)
    for node in "xy":
        cluster.node(node)
    cluster.serve("glm", nodes=["x", "y"], gpus=8)
    return cluster


async def test_after_the_pods_of_a_cluster_its_prometheus_is_read(sessions, litellm, clusters, prometheus):
    a = await serving(clusters)
    prometheus.gpus("glm-5d9c-0", 0.9)
    prometheus.gpus("glm-5d9c-1", 0.5)
    prometheus.says("glm-5d9c-0", running=3, rpm=60, kv=0.4)
    await job.read_once()
    row = (await stored(sessions))[str(a.id)]
    glm = row.usage["workloads"]["serving/Deployment/glm"]
    assert row.usage["days"] == 1 and glm["idle"] is None
    assert glm["now"]["util"] == {H200: [0.7, 16]} and glm["now"]["rpm"] == 60
    assert row.usage_error is None and datetime.now(UTC) - row.usage_seen_at < timedelta(seconds=30)

    await later(sessions)
    prometheus.forget()
    prometheus.gpus("glm-5d9c-0", 0.1)
    await job.read_once()
    glm = (await stored(sessions))[str(a.id)].usage["workloads"]["serving/Deployment/glm"]
    assert glm["now"]["util"] == {H200: [0.1, 8]} and glm["high"]["util"] == {H200: 0.7} and glm["high"]["rpm"] == 60


async def test_a_time_zone_that_does_not_exist_stops_nothing(sessions, litellm, clusters, prometheus, monkeypatch):
    monkeypatch.setattr(settings, "schedule_timezone", "")
    a = await serving(clusters)
    await job.read_once()
    row = (await stored(sessions))[str(a.id)]
    assert row.usage_error is None and row.usage["days"] == 1


async def test_all_workers_ask_a_prometheus_once(sessions, litellm, clusters, prometheus):
    await serving(clusters)
    await asyncio.gather(job.read_once(), job.read_once(), job.read_once())
    questions = [query for _, _, query in prometheus.asked]
    assert 0 < len(questions) == len(set(questions)) < 8


async def test_what_is_wrong_with_prometheus_leaves_the_cluster_as_it_is(
    sessions, litellm, clusters, prometheus, monkeypatch, caplog,
):
    a = await serving(clusters, prometheus_token_encrypted=crypto.encrypt(SECRET))
    prometheus.gpus("glm-5d9c-0", 0.9)
    caplog.set_level(logging.INFO)
    await job.read_once()
    before = (await stored(sessions))[str(a.id)]
    monkeypatch.setattr(job, "_USAGE_PATIENCE", 0.3)

    async def refused():
        raise httpx.ConnectError(f"{WHERE} {SECRET}")

    async def slow():
        await asyncio.sleep(5)

    for wait, answer, error in (
        (None, (503, {}, SECRET.encode()), "HTTP 503"), (refused, None, "ConnectError"), (slow, None, "timeout"),
    ):
        await later(sessions)
        a.node(f"new-{error}")
        prometheus.before, prometheus.answer = wait, answer
        await job.read_once()
        row = (await stored(sessions))[str(a.id)]
        assert row.usage_error == error and row.error is None
        assert row.usage == before.usage and row.usage_seen_at == before.usage_seen_at
        assert row.data["pools"][0]["total"] > before.data["pools"][0]["total"] and row.seen_at > before.seen_at
    for told in (caplog.text, json.dumps([row.usage, row.data])):
        assert SECRET not in told and "prometheus.example" not in told


async def test_a_slow_prometheus_keeps_nobody_waiting_for_the_pods(sessions, litellm, clusters, prometheus):
    a = await serving(clusters)
    asked, go_on = asyncio.Event(), asyncio.Event()

    async def wait():
        asked.set()
        await go_on.wait()

    prometheus.before = wait
    turn = asyncio.create_task(job.read_once())
    await asyncio.wait_for(asked.wait(), 5)
    row = (await stored(sessions))[str(a.id)]
    assert row.data["pools"][0]["total"] == 16 and row.usage is None
    go_on.set()
    await turn
    assert (await stored(sessions))[str(a.id)].usage


async def test_a_cluster_without_prometheus_says_so_and_forgets_what_it_had(sessions, litellm, clusters, prometheus):
    a = await serving(clusters)
    prometheus.gpus("glm-5d9c-0", 0.9)
    await job.read_once()
    async with sessions() as db:
        await db.execute(update(Cluster).values(prometheus_url=None))
        await db.commit()
    await later(sessions)
    asked = len(prometheus.asked)
    await job.read_once()
    row = (await stored(sessions))[str(a.id)]
    assert (row.usage, row.usage_seen_at, row.usage_error) == (None, None, "not_connected")
    assert len(prometheus.asked) == asked


async def test_clusters_that_cannot_be_told_apart_in_one_prometheus_are_not_read(
    sessions, litellm, clusters, prometheus,
):
    a, b = await serving(clusters, "a"), await serving(clusters, "b")
    await job.read_once()
    rows = await stored(sessions)
    assert [rows[str(one.id)].usage_error for one in (a, b)] == ["settings"] * 2 and not prometheus.asked


async def test_the_prometheus_of_the_portal_is_that_of_its_own_cluster(
    sessions, litellm, clusters, prometheus, monkeypatch,
):
    own = await clusters("default")
    monkeypatch.setattr(settings, "kubeconfig_path", "/somewhere")
    monkeypatch.setattr(settings, "prometheus_url", WHERE)
    own.node("x")
    own.serve("glm", nodes=["x"])
    prometheus.gpus("glm-5d9c-0", 0.9)
    await job.read_once()
    assert (await stored(sessions))["default"].usage["workloads"]["serving/Deployment/glm"]["now"]["util"]


async def test_the_days_before_are_put_together_once_and_old_ones_go(
    sessions, litellm, clusters, prometheus, monkeypatch,
):
    a = await serving(clusters)
    prometheus.gpus("glm-5d9c-0", 0.1)
    today = datetime.now(job.schedule_tz()).date()
    of = {"high": {"kv": None, "running": None, "waiting": None, "rpm": 80}, "util": {H200: [0.5, 0.6]}, "asked": True,
          "util_read": 0, "engine_read": 0, "gpus": {}}
    async with sessions() as db:
        for source in (str(a.id), str(uuid.uuid4())):
            for back in (1, 7, 8, 30):
                db.add(UsageDay(source=source, day=today - timedelta(days=back), data={
                    "at": None, "past": {"days": 0, "workloads": {}},
                    "workloads": {"serving/Deployment/glm": of | {"high": of["high"] | {"rpm": 80 + back}}}}))
        await db.commit()
    merged = []
    monkeypatch.setattr(job, "merge_past", lambda *args, merge=job.merge_past: merged.append(1) or merge(*args))
    for _ in range(3):
        await job.read_once()
        await later(sessions)
    row = (await stored(sessions))[str(a.id)]
    assert row.usage["days"] == 3 and len(merged) == 1
    assert row.usage["workloads"]["serving/Deployment/glm"]["high"]["rpm"] == 87
    async with sessions() as db:
        days = {(d.source, (today - d.day).days) for d in await db.scalars(select(UsageDay))}
    assert days == {(str(a.id), 0), (str(a.id), 1), (str(a.id), 7)}

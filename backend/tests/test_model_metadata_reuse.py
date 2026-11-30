"""A model metadata read is kept: it outlives its Job, the process and the ten-minute window."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kubernetes_asyncio.client.exceptions import ApiException

from app.services import kv_metadata

DEP = SimpleNamespace(cluster_id="gpu-west", namespace="serving")
POD = {"volumes": [{"name": "models", "persistentVolumeClaim": {"claimName": "weights"}}]}
ENGINE = {"image": "internal/vllm:1", "volumeMounts": [{"name": "models", "mountPath": "/models"}]}
QWEN = {"config": {"model_type": "qwen2"}, "source": "mount"}
HUB = {"pod": {}, "engine": {"image": "internal/vllm:1"}, "model": "acme/small"}
DAY = 86400


class Cluster:
    """The Jobs API as the metadata reader uses it."""

    def __init__(self):
        self.jobs = {}
        self.logs = {}
        self.created = self.deleted = 0

    async def read_job_status(self, namespace, name):
        if name not in self.jobs:
            raise ApiException(status=404)
        return self.jobs[name]

    async def create_job(self, namespace, manifest, *, secret=None):
        self.created += 1
        self.jobs[manifest["metadata"]["name"]] = {
            "run_id": manifest["metadata"]["labels"]["bench-run"], "active": 1, "succeeded": 0, "failed": 0,
        }

    async def delete_job(self, namespace, name):
        self.deleted += 1
        self.jobs.pop(name, None)

    async def read_job_pod_logs(self, namespace, name, tail_lines=2000):
        return self.logs.get(name, "")

    async def ensure_benchmark_job_secret(self, namespace, manifest, secret):
        pass

    def finish(self, result=None, *, job=None):
        """The Job, or every Job, ends: printing this result, or failed when there is none."""
        for name in [job] if job else list(self.jobs):
            self.jobs[name].update(active=0, succeeded=int(result is not None), failed=int(result is None))
            self.logs[name] = "" if result is None else "KV_METADATA=" + json.dumps(result)

    def expire(self):
        """ttlSecondsAfterFinished removed the finished Jobs."""
        self.jobs.clear()


class Store:
    """The stored results, with a clock the test moves."""

    UNAVAILABLE = object()

    def __init__(self):
        self.rows = {}
        self.age = 0
        self.usable = True

    async def load(self, db, key):
        if not self.usable:
            return self.UNAVAILABLE
        return (self.rows[key], self.age) if key in self.rows else None

    async def save(self, db, key, model, payload):
        if self.usable:
            self.rows[key] = payload
        return self.usable

    async def forget(self, db, key):
        self.rows.pop(key, None)


@pytest.fixture
def portal(monkeypatch):
    cluster, store = Cluster(), Store()
    monkeypatch.setattr(kv_metadata, "k8s_for_cluster", AsyncMock(return_value=cluster))
    monkeypatch.setattr(kv_metadata, "store", store, raising=False)
    kv_metadata._CACHE.clear()
    yield SimpleNamespace(cluster=cluster, store=store)
    kv_metadata._CACHE.clear()


def restart():
    """A restarted backend, or the portal's other process, holds nothing in memory."""
    kv_metadata._CACHE.clear()


async def read(model="/models/qwen", revision=None, *, pod=POD, engine=ENGINE, start=True, **options):
    return await kv_metadata.metadata_for(None, DEP, pod, engine, model, revision, start=start, **options)


async def collected(portal, result=QWEN, **target):
    """Read once to the end, then lose the Job and the process memory."""
    await read(**target)
    portal.cluster.finish(result)
    answer = await read(**target)
    portal.cluster.expire()
    restart()
    return answer


async def test_a_finished_read_is_kept_after_the_job_is_gone_and_the_backend_restarts(portal):
    assert await read() == {"pending": True}
    portal.cluster.finish(QWEN)
    assert await read() == QWEN

    portal.cluster.expire()
    restart()
    portal.store.age = 30 * DAY
    assert await read() == QWEN
    assert portal.cluster.created == 1


async def test_where_the_job_ran_does_not_decide_what_it_read(portal):
    await collected(portal)
    elsewhere = {**POD, "nodeSelector": {"gpu": "h100"}, "tolerations": [{"key": "gpu", "operator": "Exists"}]}
    assert await read(pod=elsewhere) == QWEN
    assert portal.cluster.created == 1


@pytest.mark.parametrize("change", [
    {"engine": {**ENGINE, "image": "internal/vllm:2"}},
    {"pod": {"volumes": [{"name": "models", "persistentVolumeClaim": {"claimName": "other-weights"}}]}},
    {"model": "/models/qwen-large"},
])
async def test_another_image_volume_or_model_is_read_again(portal, change):
    await collected(portal)
    assert await read(**change) == {"pending": True}
    assert portal.cluster.created == 2


async def test_refresh_discards_the_stored_result_and_reads_again(portal):
    await read()
    portal.cluster.finish(QWEN)
    await read()

    assert await read(refresh=True) == {"pending": True}
    assert (portal.cluster.deleted, portal.cluster.created, portal.store.rows) == (1, 2, {})

    replaced = {"config": {"model_type": "qwen3"}, "source": "mount"}
    portal.cluster.finish(replaced)
    assert await read() == replaced


async def test_refresh_leaves_a_read_that_is_still_running(portal):
    await read()
    assert await read(refresh=True) == {"pending": True}
    assert (portal.cluster.deleted, portal.cluster.created) == (0, 1)


@pytest.mark.parametrize("outcome", [None, {"error": "config_missing", "metadata_issue": "config_missing"}])
async def test_a_failed_read_is_not_repeated_until_the_retry_interval_passes(portal, outcome):
    failure = await collected(portal, outcome)
    assert failure["error"]

    portal.store.age = 29 * 60
    assert await read() == failure
    assert portal.cluster.created == 1

    portal.store.age = 31 * 60
    assert await read() == {"pending": True}
    assert portal.cluster.created == 2


async def test_a_failure_on_one_placement_does_not_hide_the_read_that_worked_on_another(portal):
    elsewhere = {**POD, "nodeSelector": {"gpu": "h100"}}
    await read()
    await read(pod=elsewhere)
    first, second = portal.cluster.jobs

    portal.cluster.finish(None, job=first)
    assert (await read())["error"]
    assert await read(pod=elsewhere) == {"pending": True}

    portal.cluster.finish(QWEN, job=second)
    assert await read(pod=elsewhere) == QWEN
    assert await read() == QWEN


@pytest.mark.parametrize("revision", [None, "main", "2" * 40])
async def test_a_hub_model_is_read_once_until_someone_asks_to_read_it_again(portal, revision):
    # Opening a recipe is not what reads the model: a branch that has moved on is read again on request.
    model = {**HUB, "revision": revision}
    found = {"config": {"model_type": "qwen2"}, "source": "hub", "revision": "1" * 40}
    stored = await collected(portal, found, **model)

    portal.store.age = 400 * DAY
    assert await read(**model) == stored
    assert portal.cluster.created == 1

    assert await read(**model, refresh=True) == {"pending": True}
    assert portal.cluster.created == 2


async def test_a_screen_that_never_starts_a_job_still_shows_a_stored_result(portal):
    assert await read(start=False) == {"error": "metadata not collected"}
    assert portal.cluster.created == 0

    await collected(portal)
    assert await read(start=False) == QWEN
    assert portal.cluster.created == 1


async def test_without_the_table_a_result_stays_in_process_memory_as_before(portal):
    portal.store.usable = False
    await read()
    portal.cluster.finish(QWEN)
    assert await read() == QWEN

    portal.cluster.expire()
    assert await read() == QWEN
    assert portal.cluster.created == 1

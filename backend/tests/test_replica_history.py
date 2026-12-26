"""How many replicas of a deployment were ready, and when."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from kubernetes_asyncio.client.exceptions import ApiException
from sqlalchemy import delete, select

from app.db.models.custom_model_capacity import CustomDeploymentReplicas as Row
from app.db.models.custom_model_deployment import CustomModelDeployment
from app.jobs import reconcile_deployments
from app.services.replica_history import (
    Span,
    known_since,
    note_replicas,
    read_spans,
    ready_counts,
    sets,
    units_of,
)
from tests.test_reconcile_pd import _obs

NOW = datetime(2026, 12, 28, 10, 0, 30, tzinfo=UTC)


def at(minutes=0, seconds=0):
    return NOW + timedelta(minutes=minutes, seconds=seconds)


async def add(db, name="glm", ready=3, **fields):
    dep = CustomModelDeployment(**{
        "model_name": name, "image": "engine", "model_path": "/models/glm", "ingress_host": f"{name}.example",
        "status": "Ready", "replicas": ready, "ready_replicas": ready, **fields,
    })  # fmt: skip
    db.add(dep)
    await db.flush()
    return dep


async def rows(db, dep):
    found = await db.execute(select(Row).where(Row.deployment_id == dep.id).order_by(Row.started_at))
    return [(row.started_at, row.seen_at, row.ready) for row in found.scalars()]


# ─── Writing them down ────────────────────────────────────────


async def test_the_same_count_goes_on_and_another_starts_a_row(servings):
    dep = await add(servings)
    for minute in (0, 1, 2):
        await note_replicas(servings, dep, at(minute))
    dep.ready_replicas = 5
    await note_replicas(servings, dep, at(3))
    dep.ready_replicas = 3
    await note_replicas(servings, dep, at(4))
    assert await rows(servings, dep) == [
        (at(0), at(2), {"aggregated": 3}),
        (at(3), at(3), {"aggregated": 5}),
        (at(4), at(4), {"aggregated": 3}),
    ]


async def test_what_nobody_watched_is_not_filled_in(servings):
    dep = await add(servings)
    for moment in (at(0), at(5), at(10, 1)):
        await note_replicas(servings, dep, moment)
    assert await rows(servings, dep) == [(at(0), at(5), {"aggregated": 3}), (at(10, 1), at(10, 1), {"aggregated": 3})]


async def test_two_workers_write_one_history(servings):
    dep = await add(servings)
    for moment in (at(0), at(0, 20), at(0, 10), at(0, 10), at(0, 40)):
        await note_replicas(servings, dep, moment)
    assert await rows(servings, dep) == [(at(0), at(0, 40), {"aggregated": 3})]


async def test_a_deployment_that_is_gone_from_the_cluster_has_none(servings):
    dep = await add(servings, status="Missing")
    await note_replicas(servings, dep, NOW)
    assert (await rows(servings, dep))[0][2] == {"aggregated": 0}


def test_both_pools_of_a_disaggregated_deployment():
    dep = SimpleNamespace(serving_mode="pd", status="Unhealthy", ready_replicas=4, pd_status=None)
    assert ready_counts(dep) == {"prefill": 0, "decode": 0}
    dep.pd_status = {"prefill": {"ready": 6, "desired": 6}, "decode": {"ready": None}}
    assert ready_counts(dep) == {"prefill": 6, "decode": 0}


async def test_old_rows_go_when_a_new_one_starts(servings):
    dep, other = await add(servings), await add(servings, "other")
    for one in (dep, other):
        await note_replicas(servings, one, at() - timedelta(days=32))
        await note_replicas(servings, one, at() - timedelta(days=30))
    await note_replicas(servings, dep, at())
    assert [row[0] for row in await rows(servings, dep)] == [at() - timedelta(days=30), at()]
    assert len(await rows(servings, other)) == 2


async def test_the_history_goes_with_the_deployment(servings):
    dep = await add(servings)
    await note_replicas(servings, dep, NOW)
    await servings.execute(delete(CustomModelDeployment).where(CustomModelDeployment.id == dep.id))
    assert await rows(servings, dep) == []


# ─── The pass over all deployments ────────────────────────────


async def test_a_pass_notes_what_it_could_read(servings, monkeypatch):
    broken, seen = await add(servings, "broken"), await add(servings, "seen", ready=1)
    await add(servings, "candidate", validation_state="candidate")

    async def read(_, name):
        if name.startswith("broken"):
            raise ApiException(status=500)
        return _obs(4, 4)

    k8s = MagicMock(read_deployment_status=AsyncMock(side_effect=read))
    k8s.read_service_cluster_ip = AsyncMock(return_value=None)

    @asynccontextmanager
    async def session():
        yield servings

    monkeypatch.setattr(reconcile_deployments, "async_session_factory", session)
    monkeypatch.setattr(reconcile_deployments, "LiteLLMClient", MagicMock)
    monkeypatch.setattr(reconcile_deployments, "k8s_for_cluster", AsyncMock(return_value=k8s))
    monkeypatch.setattr(reconcile_deployments, "send_deployment_event_notification", AsyncMock(return_value=False))
    before = datetime.now(UTC)
    assert (await reconcile_deployments.reconcile_once())["polled"] == 2
    [row] = (await servings.execute(select(Row))).scalars()
    assert (row.deployment_id, row.ready) == (seen.id, {"aggregated": 4})
    assert before <= row.started_at <= datetime.now(UTC)
    assert await rows(servings, broken) == []


# ─── Reading them again ───────────────────────────────────────


async def test_the_spans_of_a_period(servings):
    dep = await add(servings)
    assert await known_since(servings, dep.id) is None
    for start, ready in ((0, 3), (10, 5), (20, 2)):
        dep.ready_replicas = ready
        await note_replicas(servings, dep, at(start))
        await note_replicas(servings, dep, at(start + 5))
    assert await known_since(servings, dep.id) == at(0)
    assert await read_spans(servings, dep.id, at(5), at(12)) == [
        Span(at(0), at(5), {"aggregated": 3}),
        Span(at(10), at(15), {"aggregated": 5}),
    ]
    assert await read_spans(servings, dep.id, at(6), at(9)) == []


@pytest.mark.parametrize(("ready", "basis", "expected"), [
    ({"aggregated": 5}, {"aggregated": 1}, 5),
    ({"prefill": 6, "decode": 6}, {"prefill": 3, "decode": 2}, 2),
    ({"prefill": 4, "decode": 2}, {"prefill": 3, "decode": 2}, 1),
    ({"prefill": 4, "decode": 3}, {"prefill": 3, "decode": 2}, 4 / 3),
    ({"prefill": 6, "decode": 0}, {"prefill": 3, "decode": 2}, 0),
    ({"aggregated": 0}, {"aggregated": 1}, 0),
    ({"aggregated": None}, {"aggregated": 1}, 0),
    ({"aggregated": 5}, {"prefill": 3, "decode": 2}, 0),
    ({"prefill": 6, "decode": 6}, {"aggregated": 1}, 0),
])  # fmt: skip
def test_how_many_sets_of_the_basis(ready, basis, expected):
    assert sets(ready, basis) == pytest.approx(expected)


def test_a_minute_has_a_count_only_when_all_of_it_was_watched():
    whole = [NOW.replace(second=0) + timedelta(minutes=i) for i in range(10)]
    spans = [Span(at(0), at(3, 40), {"aggregated": 3}), Span(at(4, 40), at(7, 30), {"aggregated": 5})]
    found = units_of(spans, {"aggregated": 1}, whole)
    assert found == dict(zip([*whole[1:4], *whole[6:8]], [3, 3, 3, 5, 5], strict=True))
    assert units_of(spans, {"prefill": 1, "decode": 1}, whole) == {} and units_of(spans, {"aggregated": 1}, []) == {}


def test_minutes_without_a_replica_and_minutes_watched_twice():
    whole = [NOW.replace(second=0) + timedelta(minutes=i) for i in range(4)]
    nothing = Span(at(-1), at(2, 30), {"aggregated": 0})
    assert units_of([nothing], {"aggregated": 1}, whole) == {}
    both = [Span(at(-1), at(2, 30), {"aggregated": 2}), Span(at(0, 10), at(2, 40), {"aggregated": 2})]
    assert units_of(both, {"aggregated": 1}, whole) == dict.fromkeys(whole[:3], 2)

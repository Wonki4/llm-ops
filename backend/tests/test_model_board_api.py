"""The board as the screen gets it: from what is stored, without asking a cluster or LiteLLM."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, update

from app.api import model_board
from app.clients.k8s import K8sClient
from app.clients.litellm import LiteLLMClient
from app.db.models.custom_board_source import CustomBoardSource as Source
from app.db.models.custom_external_serving import CustomExternalServing
from app.db.models.custom_input_rule import CustomInputRule
from app.db.models.custom_k8s_cluster import CustomK8sCluster
from app.db.models.custom_user import GlobalRole
from tests.conftest import person, sign_in
from tests.test_model_board import H200, Cluster, at, litellm, model

URL = "/api/admin/serving/board"


@pytest.fixture
async def stored(client, servings, monkeypatch):
    """A cluster and LiteLLM as the worker left them. Whoever asks them now fails the test."""
    db = servings
    for owner, call in ((K8sClient, "_api_client"), (LiteLLMClient, "_request")):
        monkeypatch.setattr(owner, call, AsyncMock(side_effect=AssertionError("asked by a screen")))
    for table in (Source, CustomExternalServing, CustomK8sCluster):
        await db.execute(delete(table))
    row = CustomK8sCluster(name="A", context="x", kubeconfig_encrypted="kubeconfig-secret", namespace="serving")
    db.add(row)
    await db.flush()
    cluster = Cluster(str(row.id))
    for name in ("glm", "glm-long", "qwen"):
        cluster.runs(name)
    cluster.uses("glm", {H200: [0.5, 8]}, rpm=(60, 100))
    lite = litellm(*(model(name, at(name)) for name in ("glm", "glm-long", "qwen")))
    now = datetime.now(UTC)
    db.add_all([
        Source(source=str(row.id), seen_at=now, data=cluster.data, usage=cluster.usage, usage_seen_at=now),
        Source(source="litellm", seen_at=now, data=lite.data),
    ])
    await db.commit()
    sign_in(person("ADMIN", GlobalRole.SUPER_USER), db)
    return db


async def test_a_rule_shows_as_soon_as_it_is_saved(client, stored):
    before = (await client.get(URL)).json()
    assert before["groups"] == [] and len(before["folded"]["single"]) == 3
    steps = [{"up_to": 24000, "model": "glm"}, {"up_to": None, "model": "glm-long"}]
    stored.add(CustomInputRule(model="glm", text_steps=steps, media_steps=None))
    await stored.commit()
    answer = await client.get(URL)
    group, = answer.json()["groups"]
    assert [m["name"] for m in group["models"]] == ["glm", "glm-long"]
    assert answer.json()["pools"][0]["cluster"] == "A"
    assert "secret" not in answer.text


async def test_how_busy_the_gpus_are_comes_from_what_is_stored(client, stored):
    result = (await client.get(URL)).json()
    usage = next(g["units"][0]["usage"] for g in result["folded"]["single"] if g["id"] == "glm")
    assert usage["now"]["rpm"] == 60 and [p["now"] for p in usage["pools"].values()] == [0.5]
    assert [(one["name"], one["state"]) for one in result["usage"]] == [("A", "read")]
    long_ago = datetime.now(UTC) - timedelta(minutes=5)
    await stored.execute(update(Source).values(usage_seen_at=long_ago, usage_error="timeout"))
    await stored.commit()
    result = (await client.get(URL)).json()
    assert [(one["state"], one["error"]) for one in result["usage"]] == [("late", "timeout")] and not result["late"]


async def test_a_cluster_that_has_no_row_yet_is_still_to_be_read(client, stored):
    await stored.execute(delete(Source))
    await stored.commit()
    result = (await client.get(URL)).json()
    assert [(late["name"], late["seen_at"], late["error"]) for late in result["late"]] == [
        (None, None, None), ("A", None, None)]
    assert result["read_at"] is None


async def test_a_row_that_stands_for_no_cluster_is_left_out(client, stored):
    now = datetime.now(UTC) - timedelta(seconds=5)
    stored.add(Source(source="0b0f5c9e-0000-4000-8000-000000000000", seen_at=now, data=Cluster("x", total=7).data))
    await stored.commit()
    assert [p["total"] for p in (await client.get(URL)).json()["pools"]] == [128]


async def test_the_cluster_of_the_portals_own_kubeconfig(client, stored):
    own = Cluster("default", None)
    own.runs("mine", 8, "own")
    stored.add(Source(source="default", seen_at=datetime.now(UTC), data=own.data))
    await stored.commit()
    result = (await client.get(URL)).json()
    assert result["clusters"] == [{"id": result["clusters"][0]["id"], "name": "A"}, {"id": "default", "name": None}]


async def test_only_super_admins_see_the_board(client, stored):
    sign_in(person("KIM", GlobalRole.USER), stored)
    assert (await client.get(URL)).status_code == 403


def test_the_router_is_the_only_way_in():
    assert [route.path for route in model_board.router.routes] == [URL]

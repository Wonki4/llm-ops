"""What a super admin is told about the amount a model can take, and what they save."""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from app.api.benchmarks import _serving_snapshot
from app.clients.litellm import get_litellm_client
from app.db.models.custom_benchmark_run import CustomBenchmarkRun
from app.db.models.custom_llmd_stack import CustomLlmdStack
from app.db.models.custom_model_capacity import CustomDeploymentReplicas, CustomModelCapacity, CustomModelMinute
from app.db.models.custom_user import GlobalRole
from app.main import app
from app.services.benchmark_credentials import public_snapshot
from app.services.capacity_identity import deployment_identity
from app.services.litellm_registration import registration_preview
from app.services.model_minutes import save_collected_until
from tests.conftest import person, sign_in
from tests.test_measured_value import run as measured_run
from tests.test_recipe_deployment_capacity import WORKLOAD
from tests.test_replica_history import add

URL = "/api/admin/model-capacity"
WHAT_IF = f"{URL}/what-if"
UNTIL = datetime(2026, 12, 22, 14, tzinfo=UTC)
NOTHING = {"rpm": None, "input_tpm": None, "output_tpm": None}


def route(name, base, model="hosted_vllm/a"):
    return {"model_name": name, "litellm_params": {"api_base": base, "model": model}}


@pytest.fixture
def litellm(client, servings):
    """LiteLLM, for a super admin who is signed in."""
    sign_in(person("ADMIN", GlobalRole.SUPER_USER), servings)
    fake = AsyncMock(get_model_info=AsyncMock(return_value=[]))
    app.dependency_overrides[get_litellm_client] = lambda: fake
    return fake


ONE = {"aggregated": 1}
SET = {"prefill": 3, "decode": 2}
PD = {"serving_mode": "pd", "pd_config": {"prefill": {"replicas": 6}, "decode": {"replicas": 4}}}


def leads_to(dep, name="glm-5"):
    """The connection LiteLLM has for a deployment that is registered under ``name``."""
    to = registration_preview(dep, f"https://{dep.ingress_host}" if dep.serving_mode == "pd" else None)
    return route(name, to["api_base"], to["litellm_model"])


async def watched(db, dep, ready, since=60, to=0):
    """This many replicas were ready from ``since`` to ``to`` minutes before UNTIL."""
    start, end = (UNTIL - timedelta(minutes=before) for before in (since, to))
    db.add(CustomDeploymentReplicas(deployment_id=dep.id, started_at=start, seen_at=end, ready=ready))
    await db.commit()


async def deployed(db, litellm, ready=5, **fields):
    """glm-5 on one deployment with an hour of history."""
    dep = await add(db, "glm", ready=ready, **fields)
    litellm.get_model_info.return_value = [leads_to(dep)]
    await watched(db, dep, {"aggregated": ready})
    return dep


async def busy(db, *minutes, model="glm-5", late=0, cached=0):
    """(minutes before UNTIL, requests) with 100 input, ``cached`` of them, and 40 output tokens a call."""
    for before, requests in minutes:
        db.add(
            CustomModelMinute(
                model=model, minute=UNTIL - timedelta(minutes=before), requests=requests, input_tokens=requests * 100,
                output_tokens=requests * 40, known=requests, unanswered=0, late=[late] * 8,
                cached_tokens=requests * cached, failed=0, failed_input_tokens=0,
            )
        )  # fmt: skip
    await save_collected_until(db, UNTIL)
    await db.commit()


async def saved(db):
    rows = await db.execute(select(CustomModelCapacity.__table__).order_by(CustomModelCapacity.model))
    return {row.model: (row.rpm, row.input_tpm, row.output_tpm, row.first_token, row.updated_by) for row in rows}


async def read(client, model="glm-5", **asked):
    answer = await client.get(URL, params={"model": model, **asked})
    assert answer.status_code == 200, answer.text
    return answer.json()


async def save(client, model="glm-5", **values):
    return await client.put(URL, params={"model": model}, json={**NOTHING, "first_token": 5, **values})


# ─── Who, and what may be asked ───────────────────────────────


@pytest.mark.parametrize(("method", "path"), [("GET", URL), ("GET", WHAT_IF), ("PUT", URL)])
async def test_only_a_super_admin(client, db, method, path):
    sign_in(person("HONG"), db)
    body = {"rpm": 1, "first_token": 5} if method == "PUT" else None
    answer = await client.request(method, path, params={"model": "glm-5", "name": "glm-5"}, json=body)
    assert answer.status_code == 403
    assert await saved(db) == {}


@pytest.mark.parametrize("asked", [{"first_token": 4}, {"days": 2}, {"model": ""}])
async def test_a_question_that_makes_no_sense(client, litellm, asked):
    assert (await client.get(URL, params={"model": "glm-5", **asked})).status_code == 422


@pytest.mark.parametrize("asked", [{"rpm": 0}, {"rpm": -1}, {"input_tpm": 10**12}, {"rpm": "abc"}, {"name": []}])
async def test_a_what_if_that_makes_no_sense(client, litellm, asked):
    assert (await client.get(WHAT_IF, params={"name": "glm-5", **asked})).status_code == 422


@pytest.mark.parametrize("values", [{"rpm": 0}, {"output_tpm": 10**12}, {"rpm": 1.5}, {"first_token": 4}])
async def test_a_value_that_makes_no_sense(client, db, litellm, values):
    assert (await save(client, **values)).status_code == 422
    assert await saved(db) == {}


# ─── The records ──────────────────────────────────────────────


async def test_a_model_without_records(client, litellm):
    assert await read(client, "org/new") == {
        "names": ["org/new"], "partly_shared": [], "names_known": True, "basis": None, "deployment": None,
        "running": None, "stored": None, "measured": None, "until": None, "days": 14, "first_token": 5,
        "input_known": True, "since": None, "left_out": 0, "without_replicas": 0,
        "recorded": {"state": "none", "met": 0, "rates": None, "gap": None, "shape": None}, "hours": [],
    }  # fmt: skip


async def test_the_records_of_a_model(client, db, litellm):
    await busy(db, *((before, 10) for before in range(1, 61)))
    await busy(db, (1, 999), model="other")
    found = await read(client)
    assert found["recorded"] == {
        "state": "never_busy", "met": 60, "gap": None,
        "rates": {"rpm": 10, "input_tpm": 1000, "output_tpm": 400},
        "shape": {"requests": 600, "input_tokens": 100, "output_tokens": 40, "cached": 0},
    }  # fmt: skip
    assert datetime.fromisoformat(found["until"]) == UNTIL
    [hour] = found["hours"]
    assert datetime.fromisoformat(hour.pop("at")) == UNTIL - timedelta(hours=1)
    assert hour == {"rpm": 10, "input_tpm": 1000, "output_tpm": 400, "slow": False}


async def test_input_that_was_cached_is_left_out(client, db, litellm):
    await busy(db, *((before, 10) for before in range(1, 61)), cached=90)
    found = await read(client)
    assert found["recorded"]["rates"] == {"rpm": 10, "input_tpm": 100, "output_tpm": 400}
    assert found["recorded"]["shape"]["cached"] == 0.9 and found["hours"][0]["input_tpm"] == 100


async def test_a_gap_says_in_which_measure(client, db, litellm):
    await busy(db, *((before, 10) for before in range(100, 160)))
    await busy(db, *((before, 90) for before in range(1, 11)), late=90)
    recorded = (await read(client))["recorded"]
    assert (recorded["state"], recorded["gap"]) == ("gap", {"rate": "rpm", "held": 10, "slow_at": 90})


async def test_the_period_ends_with_what_was_collected(client, db, litellm):
    await busy(db, (1, 1), (24 * 60, 2), (24 * 60 + 1, 4), (14 * 24 * 60, 8), (14 * 24 * 60 + 1, 16))
    assert [h["rpm"] for h in (await read(client, days=1))["hours"]] == [2, 1]
    assert [h["rpm"] for h in (await read(client))["hours"]] == [8, 4, 2, 1]
    assert [h["rpm"] for h in (await read(client, days=30))["hours"]] == [16, 8, 4, 2, 1]


async def test_what_if(client, db, litellm):
    await busy(db, (3, 900), (1, 100))
    await busy(db, (3, 300), model="b")
    asked = {"name": ["glm-5", "b"], "rpm": 600, "output_tpm": 48_000}
    answer = await client.get(WHAT_IF, params=asked)
    assert answer.json() == {"requests": 1300, "refused": 600, "spells": 0, "over": 0, "judged": 2}
    assert (await client.get(WHAT_IF, params={"name": "glm-5"})).json()["refused"] == 0


async def test_what_if_nothing_was_collected(client, litellm):
    answer = await client.get(WHAT_IF, params={"name": "glm-5", "rpm": 1})
    assert answer.json() == {"requests": 0, "refused": 0, "spells": 0, "over": 0, "judged": 0}


# ─── Names on the same servers ────────────────────────────────


async def test_names_on_the_same_server_count_and_are_saved_together(client, db, litellm):
    litellm.get_model_info.return_value = [route("org/a", "https://one/v1"), route("b", "https://one/v1/")]
    await busy(db, *((before, 10) for before in range(1, 61)), model="org/a")
    await busy(db, *((before, 7) for before in range(1, 61)), model="b")
    for name in ("org/a", "b"):
        found = await read(client, name)
        assert (found["names"], found["partly_shared"]) == (["b", "org/a"], [])
        assert found["recorded"]["rates"]["rpm"] == 17
    answer = await save(client, "org/a", rpm=600, output_tpm=170_000, first_token=10)
    assert answer.status_code == 200 and answer.json()["names"] == ["b", "org/a"]
    assert await saved(db) == dict.fromkeys(("b", "org/a"), (600, None, 170_000, 10, "ADMIN"))
    stored = (await read(client, "b"))["stored"]
    assert datetime.fromisoformat(stored.pop("updated_at")).tzinfo
    assert stored == {"rpm": 600, "input_tpm": None, "output_tpm": 170_000, "first_token": 10, "updated_by": "ADMIN",
                      "basis": None, "deployment_id": None, "everywhere": True}  # fmt: skip


async def test_a_name_that_shares_a_part_is_told_and_not_added(client, db, litellm):
    litellm.get_model_info.return_value = [
        route("a", "https://one/v1"), route("mix", "https://one/v1"), route("mix", "https://two/v1"),
        route("far", "https://two/v1"),
    ]  # fmt: skip
    await busy(db, (1, 10), model="a")
    await busy(db, (1, 7), model="mix")
    found = await read(client, "a")
    assert (found["names"], found["partly_shared"], found["hours"][0]["rpm"]) == (["a"], ["mix"], 10)
    assert (await read(client, "mix"))["partly_shared"] == ["a", "far"]
    await save(client, "a", rpm=5)
    assert list(await saved(db)) == ["a"]


async def test_another_model_at_the_same_address_is_another_server(client, litellm):
    litellm.get_model_info.return_value = [route("a", "https://one"), route("b", "https://one", "hosted_vllm/b")]
    found = await read(client, "a")
    assert (found["names"], found["partly_shared"]) == (["a"], [])


async def test_models_without_an_address_stand_alone(client, litellm):
    outside = [route(name, base, "openai/gpt-4o") for name, base in (("a", None), ("b", None), ("c", ""))]
    litellm.get_model_info.return_value = [*outside, {"model_name": "d"}, {"model_name": None}]
    for name in ("a", "c", "d"):
        found = await read(client, name)
        assert (found["names"], found["partly_shared"]) == ([name], [])


async def test_a_name_added_later_shows_the_saved_value(client, db, litellm):
    litellm.get_model_info.return_value = [route("a", "https://one")]
    await save(client, "a", rpm=600)
    litellm.get_model_info.return_value += [route("b", "https://one")]
    stored = (await read(client, "b"))["stored"]
    assert (stored["rpm"], stored["everywhere"]) == (600, False)
    assert (await save(client, "b", rpm=600)).json()["stored"]["everywhere"]
    assert await saved(db) == dict.fromkeys("ab", (600, None, None, 5, "ADMIN"))


async def test_a_name_that_brings_other_values_to_the_server(client, db, litellm):
    litellm.get_model_info.return_value = [route("a", "https://one"), route("b", "https://two")]
    await save(client, "a", rpm=600)
    await save(client, "b", rpm=50)
    earlier = CustomModelCapacity.updated_at - timedelta(days=1)
    await db.execute(update(CustomModelCapacity).where(CustomModelCapacity.model == "a").values(updated_at=earlier))
    litellm.get_model_info.return_value = [route("a", "https://one"), route("b", "https://one")]
    for name in "ab":
        stored = (await read(client, name))["stored"]
        assert (stored["rpm"], stored["everywhere"]) == (50, False)


async def test_without_litellm_the_records_show_and_nothing_is_saved(client, db, litellm):
    await busy(db, (1, 10))
    await save(client, rpm=5)
    litellm.get_model_info.side_effect = RuntimeError("down")
    found = await read(client)
    assert (found["names"], found["names_known"], found["measured"]) == (["glm-5"], False, None)
    assert found["hours"][0]["rpm"] == 10 and found["stored"]["rpm"] == 5
    answer = await save(client, rpm=9)
    assert answer.status_code == 502
    assert answer.json()["detail"] == "LiteLLM did not say which names share the servers of this model. Try again later"
    assert (await saved(db))["glm-5"][0] == 5


# ─── What is saved, and what was measured ─────────────────────


async def test_three_empty_values_remove_the_rows(client, db, litellm):
    litellm.get_model_info.return_value = [route("a", "https://one"), route("b", "https://one")]
    await save(client, "a", rpm=600)
    await save(client, "other", rpm=1)
    answer = await save(client, "b")
    assert answer.json() == {"names": ["a", "b"], "stored": None}
    assert list(await saved(db)) == ["other"]


async def test_the_saved_target_is_used_until_another_is_asked(client, db, litellm):
    await save(client, rpm=1, first_token=20)
    assert (await read(client))["first_token"] == 20
    assert (await read(client, first_token=3))["first_token"] == 3


# ─── For one replica ──────────────────────────────────────────


async def test_the_records_of_one_replica(client, db, litellm):
    dep = await deployed(db, litellm)
    await busy(db, *((before, 1000) for before in range(1, 61)))
    found = await read(client)
    assert (found["basis"], found["running"]) == (ONE, 5)
    assert found["deployment"] == {"id": str(dep.id), "name": "glm", "ready": {"aggregated": 5}}
    assert found["recorded"]["rates"] == {"rpm": 200, "input_tpm": 20_000, "output_tpm": 8000}
    assert found["recorded"]["shape"]["requests"] == 60_000
    assert [hour["rpm"] for hour in found["hours"]] == [200]
    assert (found["left_out"], found["since"]) == (0, None)


async def test_minutes_whose_replicas_nobody_knows_are_left_out(client, db, litellm):
    dep = await deployed(db, litellm)
    await busy(db, *((before, 1000) for before in range(1, 101)))
    found = await read(client)
    assert (found["left_out"], found["recorded"]["met"]) == (40, 60)
    assert datetime.fromisoformat(found["since"]) == UNTIL - timedelta(hours=1)
    await db.execute(update(CustomDeploymentReplicas).values(started_at=UNTIL - timedelta(minutes=5)))
    found = await read(client)
    assert (found["left_out"], found["recorded"]["state"]) == (95, "few_records")
    # Counted from the start of the period, and a gap in the middle.
    await watched(db, dep, {"aggregated": 5}, since=20_160 + 5, to=10)
    found = await read(client)
    assert (found["left_out"], found["since"]) == (5, None)


async def test_a_stopped_deployment_that_is_still_called(client, db, litellm):
    """How many replicas there were is known: none. That is not the same as not knowing."""
    dep = await deployed(db, litellm, ready=0)
    await busy(db, *((before, 1000) for before in range(1, 61)))
    found = await read(client)
    assert (found["recorded"]["state"], found["hours"]) == ("none", [])
    assert (found["left_out"], found["without_replicas"], found["since"]) == (0, 60, None)
    # Ten minutes from before anybody watched, and forty with replicas.
    await db.execute(update(CustomDeploymentReplicas).values(started_at=UNTIL - timedelta(minutes=10)))
    await watched(db, dep, {"aggregated": 5}, since=50, to=10)
    found = await read(client)
    assert (found["left_out"], found["without_replicas"], found["recorded"]["met"]) == (10, 10, 40)


async def test_no_count_at_all(client, db, litellm):
    dep = await add(db)
    litellm.get_model_info.return_value = [leads_to(dep)]
    await busy(db, (1, 10))
    found = await read(client)
    assert (found["recorded"]["state"], found["left_out"], found["since"]) == ("none", 1, None)
    assert found["hours"] == []


async def test_where_there_is_no_single_deployment_it_is_the_whole_model(client, db, litellm):
    one, two = await add(db, "one"), await add(db, "two")
    trial = await add(db, "trial", validation_state="candidate")
    await busy(db, *((before, 1000) for before in range(1, 61)))
    for connections in (
        [leads_to(one), leads_to(two)],
        [leads_to(one), route("glm-5", "https://outside/v1")],
        [route("glm-5", "https://outside/v1")],
        [leads_to(trial)],
        [],
    ):
        litellm.get_model_info.return_value = connections
        found = await read(client)
        assert (found["basis"], found["deployment"], found["running"]) == (None, None, None)
        assert found["recorded"]["rates"]["rpm"] == 1000 and found["left_out"] == 0


async def test_a_deployment_that_no_longer_renders_does_not_close_the_tab_of_others(client, db, litellm, caplog):
    dep = await deployed(db, litellm)
    await add(db, "old", vllm_extra_args=["--port", "abc"])
    found = await read(client)
    assert (found["basis"], found["deployment"]["id"]) == (ONE, str(dep.id))
    assert "deployment old cannot be worked out: --port must be" in caplog.text
    assert (await save(client, rpm=200, basis=ONE, deployment=str(dep.id))).status_code == 200


async def test_a_deployment_behind_a_router_with_another_address(client, db, litellm):
    """A router that was there before keeps its own address, and that is where the name leads."""
    stack = CustomLlmdStack(
        name="shared", target_model_name="glm", namespace="serving", argo_app_name="shared", values_snapshot={},
        ingress_host="router.example",
    )  # fmt: skip
    db.add(stack)
    await db.flush()
    both = {"prefill": {"ready": 6}, "decode": {"ready": 4}}
    dep = await add(db, "glm", router_stack_id=stack.id, pd_status=both, **PD)
    to = registration_preview(dep, "https://router.example")
    litellm.get_model_info.return_value = [route("glm-5", to["api_base"], to["litellm_model"])]
    found = await read(client)
    assert (found["basis"], found["running"]) == (SET, 2)
    # Its own host leads to nothing then.
    litellm.get_model_info.return_value = [leads_to(dep)]
    assert (await read(client))["basis"] is None


async def test_a_set_of_both_pools(client, db, litellm, monkeypatch):
    dep = await add(db, "glm", pd_status={"prefill": {"ready": 6}, "decode": {"ready": 3}}, **PD)
    litellm.get_model_info.return_value = [leads_to(dep)]
    await watched(db, dep, {"prefill": 6, "decode": 4})
    await busy(db, *((before, 1000) for before in range(1, 61)))
    found = await read(client)
    assert (found["basis"], found["running"]) == (SET, 1.5)
    assert found["deployment"]["ready"] == {"prefill": 6, "decode": 3}
    assert found["recorded"]["rates"]["rpm"] == 500
    assert (await save(client, rpm=400, basis=SET, deployment=str(dep.id))).status_code == 200
    # Another ratio, configured and measured. What was saved keeps its meaning.
    dep.pd_config = {"prefill": {"replicas": 4}, "decode": {"replicas": 4}}
    run = measured_run(snapshot={"serving_mode": "pd", "pd_config": dep.pd_config})
    monkeypatch.setattr("app.api.model_capacity.fitting_run", AsyncMock(return_value=run))
    found = await read(client)
    assert found["basis"] == found["stored"]["basis"] == SET
    assert found["measured"]["rates"]["rpm"] == 288


async def test_a_deployment_that_was_stopped(client, db, litellm):
    dep = await deployed(db, litellm)
    await validated(db, dep, replicas=5)
    dep.status, dep.replicas, dep.ready_replicas = "Stopped", 0, 0
    await db.commit()
    found = await read(client)
    assert (found["running"], found["deployment"]["ready"]) == (0, {"aggregated": 0})
    assert found["measured"]["rates"]["rpm"] == 76


# ─── The records and the validation, side by side ─────────────


async def validated(db, dep, replicas=2, rpm=480, input_tokens=4096, **metrics):
    """A benchmark that measured this deployment with ``replicas``."""
    now, dep.replicas = dep.replicas, replicas
    rates = {"rpm": rpm, "input_tpm": rpm * input_tokens, "output_tpm": rpm * 512}
    run = CustomBenchmarkRun(
        id=uuid4(), model_name="glm", tool="portal", kind="capacity", created_by="ADMIN", status="succeeded",
        deployment_id=dep.id, k8s_namespace="default", ephemeral=True, created_at=UNTIL,
        serving_snapshot=public_snapshot(_serving_snapshot(dep)),
        params={"_capacity_identity": deployment_identity(dep), **WORKLOAD, "random_input_len": input_tokens},
        result={
            "capacity_search": {"scope": "deployment", "confirmed": True, "best": {"slo_rates": rates}},
            "metrics": metrics,
        },
    )  # fmt: skip
    dep.replicas = now
    db.add(run)
    await db.commit()
    return run


async def test_the_measured_value_of_one_replica(client, db, litellm):
    dep = await deployed(db, litellm)
    run = await validated(db, dep)
    found = (await read(client))["measured"]
    assert datetime.fromisoformat(found.pop("measured_at")) == UNTIL
    assert found == {
        "run_id": str(run.id), "rates": {"rpm": 192, "input_tpm": 78_643, "output_tpm": 98_304},
        "input_unknown": None, "shape": {"input_tokens": 4096, "output_tokens": 512, "cached": 0.9},
        "cached_from": "load", "input_times": None,
    }  # fmt: skip
    # For the whole model it says nothing: other servers take a part of the calls.
    litellm.get_model_info.return_value.append(route("glm-5", "https://outside/v1"))
    assert (await read(client))["measured"] is None


@pytest.mark.parametrize(("input_tokens", "calls", "times"), [
    (80, 100, None), (79, 100, 100 / 79), (200, 100, None), (201, 100, 100 / 201), (10, 99, None),
])  # fmt: skip
async def test_calls_much_longer_or_shorter_than_the_measured_ones(client, db, litellm, input_tokens, calls, times):
    await validated(db, await deployed(db, litellm), input_tokens=input_tokens)
    await busy(db, (90, calls))  # Nobody knows the replicas of this minute. Its calls still count here.
    assert (await read(client))["measured"]["input_times"] == (times and pytest.approx(times))


@pytest.mark.parametrize(("cached", "known"), [(98, True), (99, False)])
async def test_pools_that_report_all_input_as_cached(client, db, litellm, monkeypatch, cached, known):
    """vLLM before 0.31 counts what the decode got from the prefill."""
    dep = await add(db, "glm", pd_status={"prefill": {"ready": 6}, "decode": {"ready": 4}}, **PD)
    litellm.get_model_info.return_value = [leads_to(dep)]
    await watched(db, dep, {"prefill": 6, "decode": 4})
    await busy(db, *((before, 1000) for before in range(1, 61)), cached=cached)
    run = measured_run(snapshot={"serving_mode": "pd", "pd_config": dep.pd_config})
    monkeypatch.setattr("app.api.model_capacity.fitting_run", AsyncMock(return_value=run))
    found = await read(client)
    assert found["input_known"] is known
    assert found["recorded"]["rates"] == {"rpm": 500, "input_tpm": 1000 if known else None, "output_tpm": 20_000}
    assert found["recorded"]["shape"]["cached"] == (0.98 if known else None)
    assert found["measured"]["rates"] == {"rpm": 192, "input_tpm": 78_643 if known else None, "output_tpm": 98_304}
    assert found["measured"]["input_unknown"] == (None if known else "pd")


async def test_ordinary_serving_may_read_all_from_the_cache(client, db, litellm):
    await deployed(db, litellm)
    await busy(db, *((before, 1000) for before in range(1, 61)), cached=99)
    found = await read(client)
    assert found["input_known"] and found["recorded"]["rates"]["input_tpm"] == 200


# ─── Saving for one replica ───────────────────────────────────


async def test_the_basis_is_saved_with_the_value(client, db, litellm):
    dep = await deployed(db, litellm)
    litellm.get_model_info.return_value.append(leads_to(dep, "b"))
    answer = await save(client, rpm=200, basis=ONE, deployment=str(dep.id))
    assert answer.status_code == 200, answer.text
    rows = (await db.execute(select(CustomModelCapacity))).scalars().all()
    assert {(row.model, row.deployment_id) for row in rows} == {("b", dep.id), ("glm-5", dep.id)}
    stored = (await read(client, "b"))["stored"]
    assert (stored["basis"], stored["deployment_id"], stored["everywhere"]) == (ONE, str(dep.id), True)
    await db.execute(update(CustomModelCapacity).where(CustomModelCapacity.model == "b").values(basis=None))
    assert (await read(client))["stored"]["everywhere"] is False


async def test_a_value_of_the_whole_model_has_no_basis(client, db, litellm):
    assert (await save(client, rpm=200)).status_code == 200
    whole = select(CustomModelCapacity.model).where(CustomModelCapacity.basis.is_(None))
    assert (await db.scalars(whole)).all() == ["glm-5"]


async def test_the_deployment_changed_while_the_page_was_open(client, db, litellm):
    dep, two = await deployed(db, litellm), await add(db, "two")
    for shown in (
        {},
        {"basis": ONE, "deployment": str(two.id)},
        {"basis": SET, "deployment": str(dep.id)},
    ):
        answer = await save(client, rpm=200, **shown)
        assert (answer.status_code, answer.json()["detail"]) == (409, (
            "The deployment behind this model has changed since you opened the page. Reload it and check the values"
        ))  # fmt: skip
    litellm.get_model_info.return_value.append(leads_to(two))
    assert (await save(client, rpm=200, basis=ONE, deployment=str(dep.id))).status_code == 409
    assert await saved(db) == {}


async def test_a_deployment_that_was_made_again(client, db, litellm):
    dep = await deployed(db, litellm)
    await save(client, rpm=200, basis=ONE, deployment=str(dep.id))
    before = str(dep.id)
    await db.delete(dep)
    await db.flush()
    again = await deployed(db, litellm)
    found = await read(client)
    assert (found["stored"]["rpm"], found["stored"]["basis"], found["stored"]["deployment_id"]) == (200, ONE, before)
    assert found["deployment"]["id"] == str(again.id) != before


async def test_without_litellm_the_saved_basis_goes_on(client, db, litellm):
    dep = await deployed(db, litellm)
    await busy(db, *((before, 1000) for before in range(1, 61)))
    await save(client, rpm=200, basis=ONE, deployment=str(dep.id))
    litellm.get_model_info.side_effect = RuntimeError("down")
    found = await read(client)
    assert (found["names_known"], found["basis"], found["running"]) == (False, ONE, 5)
    assert found["deployment"]["id"] == found["stored"]["deployment_id"]
    assert found["recorded"]["rates"]["rpm"] == 200
    assert (await save(client, rpm=9, basis=ONE, deployment=str(dep.id))).status_code == 502
    await db.delete(dep)
    await db.flush()
    found = await read(client)
    assert (found["basis"], found["deployment"], found["recorded"]["rates"]["rpm"]) == (None, None, 1000)


# ─── What if, for one replica ─────────────────────────────────


async def test_what_if_one_replica_took_at_most(client, db, litellm):
    dep = await deployed(db, litellm)
    await busy(db, (3, 1000), (1, 1000), (90, 5000))
    asked = {"name": "glm-5", "rpm": 100, "deployment": str(dep.id), "basis": json.dumps(ONE)}
    answer = await client.get(WHAT_IF, params=asked)
    assert answer.json() == {"requests": 2000, "refused": 1000, "spells": 0, "over": 0, "judged": 2}
    del asked["deployment"], asked["basis"]
    assert (await client.get(WHAT_IF, params=asked)).json()["requests"] == 7000


async def test_what_if_the_input_is_not_known(client, db, litellm):
    dep = await add(db, "glm", **PD)
    await watched(db, dep, {"prefill": 3, "decode": 2})
    await busy(db, (1, 1000), cached=99)
    asked = {"name": "glm-5", "input_tpm": 1, "deployment": str(dep.id), "basis": json.dumps(SET)}
    assert (await client.get(WHAT_IF, params=asked)).json()["refused"] == 0


@pytest.mark.parametrize("asked", [
    {"basis": json.dumps(ONE)},
    {"deployment": str(uuid4())},
    {"deployment": "glm", "basis": json.dumps(ONE)},
    *({"deployment": str(uuid4()), "basis": basis} for basis in (
        "1", "{", "{}", '{"aggregated": 0}', '{"aggregated": 1.5}', '{"prefill": 3}', '{"prefill": 3, "decode": 0}',
        '{"aggregated": 1, "prefill": 3, "decode": 2}', '{"aggregated": 1, "x": 1}',
    )),
])  # fmt: skip
async def test_a_basis_that_makes_no_sense(client, litellm, asked):
    assert (await client.get(WHAT_IF, params={"name": "glm-5", **asked})).status_code == 422

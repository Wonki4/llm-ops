"""What a super admin is told about the amount a model can take, and what they save."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import select, update

from app.clients.litellm import get_litellm_client
from app.db.models.custom_model_capacity import CustomModelCapacity, CustomModelMinute
from app.db.models.custom_user import GlobalRole
from app.main import app
from app.services import deployment_capacity
from app.services.model_minutes import save_collected_until
from tests.conftest import person, sign_in

URL = "/api/admin/model-capacity"
WHAT_IF = f"{URL}/what-if"
UNTIL = datetime(2026, 12, 22, 14, tzinfo=UTC)
NOTHING = {"rpm": None, "input_tpm": None, "output_tpm": None}


def route(name, base, model="hosted_vllm/a"):
    return {"model_name": name, "litellm_params": {"api_base": base, "model": model}}


@pytest.fixture
def capacities(monkeypatch):
    found = AsyncMock(return_value=([], None))
    monkeypatch.setattr("app.api.model_capacity.capacities", found)
    return found


@pytest.fixture
def litellm(client, db, capacities):
    """LiteLLM, for a super admin who is signed in."""
    sign_in(person("ADMIN", GlobalRole.SUPER_USER), db)
    fake = AsyncMock(get_model_info=AsyncMock(return_value=[]))
    app.dependency_overrides[get_litellm_client] = lambda: fake
    return fake


async def busy(db, *minutes, model="glm-5", late=0):
    """(minutes before UNTIL, requests) with 100 input and 40 output tokens a call."""
    for before, requests in minutes:
        db.add(
            CustomModelMinute(
                model=model, minute=UNTIL - timedelta(minutes=before), requests=requests, input_tokens=requests * 100,
                output_tokens=requests * 40, known=requests, unanswered=0, late=[late] * 8,
            )
        )  # fmt: skip
    await save_collected_until(db, UNTIL)
    await db.commit()


async def saved(db):
    rows = await db.execute(select(CustomModelCapacity.__table__).order_by("model"))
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
        "names": ["org/new"], "partly_shared": [], "names_known": True, "stored": None, "measured": None,
        "until": None, "days": 14, "first_token": 5,
        "recorded": {"state": "none", "met": 0, "rates": None, "gap": None}, "hours": [],
    }  # fmt: skip


async def test_the_records_of_a_model(client, db, litellm):
    await busy(db, *((before, 10) for before in range(1, 61)))
    await busy(db, (1, 999), model="other")
    found = await read(client)
    assert found["recorded"] == {
        "state": "never_busy", "met": 60, "gap": None,
        "rates": {"rpm": 10, "input_tpm": 1000, "output_tpm": 400},
    }  # fmt: skip
    assert datetime.fromisoformat(found["until"]) == UNTIL
    [hour] = found["hours"]
    assert datetime.fromisoformat(hour.pop("at")) == UNTIL - timedelta(hours=1)
    assert hour == {"rpm": 10, "input_tpm": 1000, "output_tpm": 400, "slow": False}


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
                      "everywhere": True}  # fmt: skip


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


async def test_without_litellm_the_records_show_and_nothing_is_saved(client, db, litellm, capacities):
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


def measured(*aliases, scaling=None, **rates):
    return {"id": "11111111-1111-1111-1111-111111111111", "aliases": list(aliases), "rates": rates,
            "scaling": scaling, "created_at": UNTIL}  # fmt: skip


async def test_the_measured_value_is_a_fifth_lower_and_may_be_on_a_later_page(client, litellm, capacities, monkeypatch):
    # The real scaling and not one written here, so that this fails when its shape changes.
    monkeypatch.setattr(deployment_capacity, "matches_at_replicas", lambda *_: True)
    run = SimpleNamespace(serving_snapshot={"replicas": 1})
    scaling = deployment_capacity.replica_scaling(
        run, SimpleNamespace(serving_mode="aggregated", replicas=3, llmd_release_id=None), 20
    )
    capacities.side_effect = [
        ([measured("other", rpm=1, input_tpm=1, output_tpm=1)], 100),
        ([
            measured("x", "glm-5", scaling=scaling, rpm=660.9, input_tpm=384_000, output_tpm=1),
            measured("glm-5", rpm=9, input_tpm=9, output_tpm=9),
        ], 200),
    ]  # fmt: skip
    found = (await read(client))["measured"]
    assert datetime.fromisoformat(found.pop("measured_at")) == UNTIL
    assert found == {
        "run_id": "11111111-1111-1111-1111-111111111111",
        "rates": {"rpm": 528, "input_tpm": 307_200, "output_tpm": 1},
        "scaling": {"measured_replicas": 1, "replicas": 3},
    }
    assert [call.kwargs["offset"] for call in capacities.await_args_list] == [0, 100]


async def test_a_failure_of_the_measured_value_leaves_the_rest(client, db, litellm, capacities):
    await busy(db, (1, 10))
    capacities.side_effect = HTTPException(502, "Could not verify the current proxy connections")
    found = await read(client)
    assert found["measured"] is None and found["names_known"] and len(found["hours"]) == 1

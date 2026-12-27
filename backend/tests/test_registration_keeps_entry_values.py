"""A LiteLLM entry holds two things the portal does not make: its prices and its access groups. Whatever
replaces the entry must hand them to the next one, or calls cost $0 and teams of a group are refused."""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.jobs import reconcile_deployments as rd
from app.services import litellm_entries
from app.services.litellm_registration import registration
from tests.test_litellm_registration import _agg, _patches
from tests.test_storage_recipes_deployments import _k8s, _refresh, _result

URL = "/api/model-deployments/{}/litellm-registration"
PRICES = {"input_cost_per_token": 4e-7, "output_cost_per_token": 1.2e-6, "cache_read_input_token_cost": 4e-8}
GROUPS = ["production", "search"]


class LiteLLM:
    """LiteLLM 1.102.0 as far as an entry goes: a price sent in model_info is dropped, one in litellm_params
    is stored and shown in both places, and a model without a price is shown with a price of 0."""

    def __init__(self, client):
        self.entries: dict[str, dict] = {}
        self.unreadable = False
        self.in_memory: list[dict] | None = None  # what a process that is behind still lists
        client.create_model = AsyncMock(side_effect=self.create)
        client.delete_model = AsyncMock(side_effect=self.delete)
        client.get_model_info = AsyncMock(side_effect=self.listed)

    def put(self, model_id, name="llama", prices=None, groups=None):
        self.entries[model_id] = {
            "model_name": name,
            "litellm_params": {"model": "hosted_vllm//models/llama", "rpm": 5, **(prices or {})},
            "model_info": {"id": model_id, "db_model": True, **({"access_groups": groups} if groups else {})},
        }

    async def create(self, *, model_name, litellm_model, model_id=None, extra_params=None, model_info=None, **_):
        model_id = model_id or str(uuid.uuid4())
        groups = (model_info or {}).get("access_groups")
        self.put(model_id, model_name, extra_params, groups)
        return {"model_info": {"id": model_id}}

    async def delete(self, model_id):
        del self.entries[model_id]
        return {}

    async def stored(self, model_id):
        """The row of its database: no price of LiteLLM's own is in it."""
        if self.unreadable:
            raise RuntimeError("connection refused")
        return self.entries.get(model_id)

    async def listed(self):
        if self.unreadable:
            raise RuntimeError("503")
        if self.in_memory is not None:
            return self.in_memory
        shown = {"input_cost_per_token": 0, "output_cost_per_token": 0}
        return [
            {
                **e,
                "model_info": {
                    **shown,
                    **{k: v for k, v in e["litellm_params"].items() if "cost" in k},
                    **e["model_info"],
                },
            }
            for e in self.entries.values()
        ]

    def only(self):
        """What the one entry has: its name, its prices and its groups."""
        (entry,) = self.entries.values()
        prices = {k: v for k, v in entry["litellm_params"].items() if "cost" in k}
        return entry["model_name"], prices, entry["model_info"].get("access_groups") or []


@pytest.fixture
def proxy(mock_litellm, monkeypatch):
    fake = LiteLLM(mock_litellm)
    monkeypatch.setattr(litellm_entries, "stored_entry", fake.stored)
    return fake


def _ready(mock_db, **kw):
    row = _agg(status="Ready", **kw)
    mock_db.execute = AsyncMock(return_value=_result(row))
    mock_db.refresh = AsyncMock(side_effect=_refresh)
    return row


@pytest.fixture
def call(client_for_user, super_user):
    async def send(method, url, **kw):
        a, b, c = _patches(_k8s())
        with a, b, c:
            async with client_for_user(super_user) as client:
                return await getattr(client, method)(url, **kw)

    return send


# ─── registering again ────────────────────────────────────────────────────────


async def test_registering_again_keeps_the_prices_and_the_groups(mock_db, proxy, call):
    row = _ready(mock_db, litellm_model_id="old")
    proxy.put("old", prices={**PRICES, "cache_creation_input_token_cost": 5e-7}, groups=GROUPS)

    resp = await call("post", URL.format(row.id))

    assert resp.status_code == 200, resp.text
    assert "old" not in proxy.entries
    assert proxy.only() == ("llama", {**PRICES, "cache_creation_input_token_cost": 5e-7}, GROUPS)


async def test_the_price_of_the_entry_wins_over_the_one_saved_earlier(mock_db, proxy, call):
    row = _ready(mock_db, litellm_model_id="old", litellm_prices=PRICES)
    changed = {"input_cost_per_token": 9e-7, "output_cost_per_token": 2e-6}  # by hand, in LiteLLM
    proxy.put("old", prices=changed)

    await call("post", URL.format(row.id))

    assert proxy.only()[1] == changed and row.litellm_prices == changed


async def test_an_entry_that_lost_its_prices_gets_the_saved_ones(mock_db, proxy, call):
    row = _ready(mock_db, litellm_model_id="old", litellm_prices=PRICES)
    proxy.put("old")

    await call("post", URL.format(row.id))

    assert proxy.only()[1] == PRICES


async def test_a_price_that_litellm_only_shows_is_not_saved(mock_db, proxy, call):
    row = _ready(mock_db, litellm_model_id="old")
    proxy.put("old")

    await call("post", URL.format(row.id))

    assert proxy.only() == ("llama", {}, []) and row.litellm_prices is None


async def test_registering_again_with_a_list_it_cannot_read_changes_nothing(mock_db, mock_litellm, proxy, call):
    row = _ready(mock_db, litellm_model_id="old")
    proxy.put("old", prices=PRICES, groups=GROUPS)
    proxy.unreadable = True

    resp = await call("post", URL.format(row.id))

    assert resp.status_code == 502
    assert resp.json()["detail"] == "Could not read the LiteLLM entry; nothing was changed"
    assert list(proxy.entries) == ["old"] and row.litellm_model_id == "old"
    mock_litellm.create_model.assert_not_awaited()


async def test_an_entry_deleted_in_litellm_is_made_with_what_was_saved(mock_db, proxy, call):
    row = _ready(mock_db, litellm_model_id="gone", litellm_prices=PRICES)
    with patch("app.api.deployment_registration.remove_entry", AsyncMock(return_value=True)):
        await call("post", URL.format(row.id))
    assert proxy.only()[1] == PRICES


# ─── a LiteLLM process whose memory is behind the others ─────────────────────


@pytest.mark.parametrize("method", ["post", "delete"])
async def test_an_entry_the_answering_process_does_not_know_yet_keeps_its_values(mock_db, proxy, call, method):
    row = _ready(mock_db, litellm_model_id="old", litellm_wanted=True)
    proxy.put("old", prices=PRICES, groups=GROUPS)
    proxy.in_memory = []

    assert (await call(method, URL.format(row.id))).status_code == 200
    if method == "delete":
        assert (row.litellm_prices, row.litellm_access_groups) == (PRICES, GROUPS)
    else:
        assert proxy.only() == ("llama", PRICES, GROUPS)


async def test_an_entry_the_answering_process_still_lists_is_made_again(mock_db, proxy, call):
    """Its id is the same as before, so the old listing would pass for the new entry."""
    row = _ready(mock_db, litellm_prices=PRICES, litellm_access_groups=GROUPS)
    await call("post", URL.format(row.id))
    proxy.in_memory = await proxy.listed()
    await call("delete", URL.format(row.id))

    assert (await call("post", URL.format(row.id))).status_code == 200

    assert proxy.only() == ("llama", PRICES, GROUPS)


# ─── taking it out and registering later ──────────────────────────────────────


async def test_unregistering_and_registering_later_keeps_them(mock_db, proxy, call):
    row = _ready(mock_db, litellm_model_id="old", litellm_wanted=True)
    proxy.put("old", prices=PRICES, groups=GROUPS)

    assert (await call("delete", URL.format(row.id))).status_code == 200
    assert proxy.entries == {} and (row.litellm_prices, row.litellm_access_groups) == (PRICES, GROUPS)

    assert (await call("post", URL.format(row.id))).status_code == 200
    assert proxy.only() == ("llama", PRICES, GROUPS)
    assert row.litellm_access_groups is None  # LiteLLM has them again; a copy here would grow old


async def test_unregistering_with_a_list_it_cannot_read_changes_nothing(mock_db, proxy, call):
    row = _ready(mock_db, litellm_model_id="old", litellm_wanted=True)
    proxy.put("old", prices=PRICES, groups=GROUPS)
    proxy.unreadable = True

    resp = await call("delete", URL.format(row.id))

    assert resp.status_code == 502 and "nothing was changed" in resp.json()["detail"]
    assert list(proxy.entries) == ["old"] and (row.litellm_model_id, row.litellm_wanted) == ("old", True)


# ─── an edit that changes what LiteLLM is told ────────────────────────────────


@pytest.mark.usefixtures("no_llmd_conversion")
async def test_a_new_call_name_gets_the_prices_and_the_groups(mock_db, mock_litellm, proxy, call):
    row = _ready(mock_db, litellm_model_id="old", litellm_wanted=True)
    proxy.put("old", prices=PRICES, groups=GROUPS)

    resp = await call("put", f"/api/model-deployments/{row.id}", json={"litellm_model_name": "meta/Llama-3"})
    assert resp.status_code == 200, resp.text
    assert proxy.entries == {} and row.litellm_model_id is None

    made = await rd._register_with_litellm(mock_litellm, row, idempotent=True)  # the worker, once it is Ready

    assert made and proxy.only() == ("meta/Llama-3", PRICES, GROUPS)
    assert row.litellm_access_groups is None


@pytest.mark.usefixtures("no_llmd_conversion")
async def test_an_edit_that_cannot_read_the_entry_leaves_it_and_says_so(mock_db, proxy, call):
    row = _ready(mock_db, litellm_model_id="old", litellm_wanted=True)
    proxy.put("old", prices=PRICES, groups=GROUPS)
    proxy.unreadable = True

    resp = await call("put", f"/api/model-deployments/{row.id}", json={"litellm_model_name": "meta/Llama-3"})

    assert resp.status_code == 200, resp.text
    assert list(proxy.entries) == ["old"] and row.litellm_model_id == "old"
    assert any("Register the deployment again" in w for w in resp.json()["warnings"])


# ─── the worker ───────────────────────────────────────────────────────────────


async def test_the_worker_reads_what_it_sends_again_under_the_lock():
    """Prices given while the pass was reading the cluster are the ones that count."""
    row = _agg(status="Ready", litellm_wanted=True)

    async def reread(dep, attribute_names, with_for_update):
        assert with_for_update and {"litellm_prices", "litellm_access_groups", "litellm_model_name"} <= {
            *attribute_names
        }
        dep.litellm_prices = PRICES

    assert await rd._still_wanted(MagicMock(refresh=reread), row)
    assert registration(row)["extra_params"] == PRICES


async def test_a_failed_registration_keeps_the_groups_for_the_next_try(mock_litellm, proxy):
    row = _agg(status="Ready", litellm_access_groups=GROUPS)
    mock_litellm.create_model = AsyncMock(side_effect=RuntimeError("503"))
    assert await rd._register_with_litellm(mock_litellm, row, idempotent=True) is None
    assert row.litellm_access_groups == GROUPS


def test_the_groups_do_not_change_the_id_of_the_entry():
    """An entry made by a lost attempt is found again even when a group was deleted in between."""
    row = _agg(status="Ready", litellm_access_groups=GROUPS)
    other = _agg(id=row.id, status="Ready")
    assert rd._registration_id(row, registration(row)) == rd._registration_id(other, registration(other))


# ─── prices given with the registration ───────────────────────────────────────


GIVEN = {"input": 0.4, "output": 1.2, "cache_read": 0.04}


async def test_prices_given_with_the_registration_are_billed(mock_db, proxy, call):
    row = _ready(mock_db)
    resp = await call("post", URL.format(row.id), json={"prices_per_million_tokens": GIVEN})
    assert resp.status_code == 200, resp.text
    assert proxy.only()[1] == PRICES and row.litellm_prices == PRICES


async def test_prices_given_before_it_is_ready_wait_with_the_request(mock_db, proxy, call):
    row = _ready(mock_db)
    row.status = "Pending"
    await call("post", URL.format(row.id), json={"prices_per_million_tokens": GIVEN})
    assert proxy.entries == {} and row.litellm_prices == PRICES and row.litellm_wanted


async def test_no_prices_clears_the_saved_ones_and_leaving_them_out_keeps_them(mock_db, proxy, call):
    row = _ready(mock_db, litellm_prices=PRICES)
    await call("post", URL.format(row.id), json={"litellm_model_name": "a"})
    assert proxy.only()[1] == PRICES

    proxy.entries.clear()
    row.litellm_model_id = None
    await call("post", URL.format(row.id), json={"prices_per_million_tokens": None})
    assert proxy.only()[1] == {} and row.litellm_prices is None


async def test_new_prices_leave_the_other_prices_of_the_entry(mock_db, proxy, call):
    row = _ready(mock_db, litellm_model_id="old")
    proxy.put("old", prices={"input_cost_per_token": 1e-6, "cache_creation_input_token_cost": 5e-7})
    await call("post", URL.format(row.id), json={"prices_per_million_tokens": GIVEN})
    assert proxy.only()[1] == {**PRICES, "cache_creation_input_token_cost": 5e-7}


@pytest.mark.parametrize("wrong", [{**GIVEN, "input": -1}, {"input": 1, "output": 1}, {**GIVEN, "other": 1}])
async def test_wrong_prices_are_refused(mock_db, proxy, call, wrong):
    row = _ready(mock_db)
    resp = await call("post", URL.format(row.id), json={"prices_per_million_tokens": wrong})
    assert resp.status_code == 422 and proxy.entries == {}


async def test_the_dialog_is_told_what_was_saved(mock_db, proxy, call):
    row = _ready(mock_db, litellm_prices=PRICES, litellm_access_groups=GROUPS)
    body = (await call("get", URL.format(row.id))).json()
    assert body["saved_prices_per_million_tokens"] == pytest.approx(GIVEN)
    assert body["saved_access_groups"] == GROUPS


async def test_an_external_serving_is_registered_with_its_prices(mock_db, proxy, call):
    mock_db.execute = AsyncMock(return_value=_result(None))
    fields = {
        "namespace": "prod", "deployment_name": "vllm", "model_name": "llama", "served_model_name": "llama",
        "api_base": "http://llama.internal/v1", "prices_per_million_tokens": GIVEN,
    }  # fmt: skip
    resp = await call("post", "/api/model-deployments/external/register", json=fields)
    assert resp.status_code == 201, resp.text
    assert proxy.only()[1] == PRICES

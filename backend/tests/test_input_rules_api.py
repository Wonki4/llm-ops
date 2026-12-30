"""Which model answers by what the input is: what a super admin saves, what they are told, and what the gateway gets."""

import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import event, text

from app.api import models_catalog
from app.clients.litellm import get_litellm_client
from app.db.models.custom_model_catalog import CustomModelCatalog
from app.db.models.custom_user import GlobalRole
from app.main import app
from app.services import input_rules, model_rate_limits
from app.services.input_rules import in_effect, where_to_count
from tests.conftest import person, sign_in

URL = "/api/admin/input-rules"
CHECK = f"{URL}/check"
OF_GLM = {"model": "glm"}


def served(name, **info):
    return {"model_name": name, "litellm_params": {"model": f"hosted_vllm/{name}"}, "model_info": {"id": name, **info}}


def step(up_to, model):
    return {"up_to": up_to, "model": model}


RULE = {"text": [step(24000, "glm"), step(None, "glm-long")], "media": [step(None, "glm-vision")]}
RULE |= {"count_on_server": False}
COUNTED = RULE | {"count_on_server": True}


@pytest.fixture
def litellm(client, db):
    """LiteLLM with four models, for a super admin who is signed in."""
    sign_in(person("ADMIN", GlobalRole.SUPER_USER), db)
    names = ("glm", "glm-long", "glm-vision", "org/any/*")
    fake = AsyncMock(get_model_info=AsyncMock(return_value=[served(name) for name in names]))
    app.dependency_overrides[get_litellm_client] = lambda: fake
    return fake


# ─── Saving ───────────────────────────────────────────────────


async def test_a_rule_is_saved_changed_and_removed(client, db, litellm):
    models = ["glm", "glm-long", "glm-vision"]
    nothing = {"rule": None, "called_by": [], "models": models, "max_input": {}, "cautions": []}
    assert (await client.get(URL, params=OF_GLM)).json() == nothing

    saved = (await client.put(URL, params=OF_GLM, json=RULE)).json()
    assert saved["rule"].pop("updated_at")
    assert saved["rule"] == RULE | {"updated_by": "ADMIN"}
    assert (await client.get(URL, params=OF_GLM)).json()["rule"]["text"] == RULE["text"]

    without = RULE | {"media": None}
    assert (await client.put(URL, params=OF_GLM, json=without)).json()["rule"]["media"] is None
    [row] = (await db.execute(text("SELECT model, media_steps IS NULL FROM custom_input_rule"))).all()
    assert tuple(row) == ("glm", True)

    assert (await client.delete(URL, params=OF_GLM)).json() == nothing
    assert (await client.delete(URL, params=OF_GLM)).status_code == 200


@pytest.mark.parametrize(
    ("rule", "message"),
    [
        ({"text": []}, "Each list takes 1 to 5 rows"),
        ({"text": [step(None, "glm-long")], "media": []}, "Each list takes 1 to 5 rows"),
        ({"text": [step(n, "glm") for n in range(1, 6)] + [step(None, "glm")]}, "Each list takes 1 to 5 rows"),
        ({"text": [step(10, "glm"), step(20, "glm-long")]}, "The last row of a list has no limit, and every other has"),
        ({"text": [step(None, "glm"), step(None, "glm-long")]}, "The last row of a list has no limit, and every other"),
        (
            {"text": [step(9, "glm"), step(9, "glm-long"), step(None, "glm")]},
            "Each row needs a higher limit than the one",
        ),
        ({"text": [step(9, "glm"), step(None, "glm")]}, "Two rows in a row call glm. Leave one of them out"),
        ({"text": [step(None, "glm-long")]}, "A rule needs at least two different models"),
        ({"text": [step(None, "glm")], "media": [step(None, "glm")]}, "A rule needs at least two different models"),
        ({"text": [step(9, "glm"), step(None, "gone")]}, "LiteLLM has no model named gone"),
        ({"text": [step(9, "glm"), step(None, "org/any/*")]}, "LiteLLM has no model named org/any/*"),
        ({"text": [step(None, "glm")], "media": [step(9, "odd"), step(None, "glm")]}, "LiteLLM has no model named odd"),
    ],
)
async def test_a_rule_that_makes_no_sense_is_refused(client, db, litellm, rule, message):
    for method, url in (("PUT", URL), ("POST", CHECK)):
        refused = await client.request(method, url, params=OF_GLM, json=rule)
        assert refused.status_code == 400
        assert refused.json()["detail"].startswith(message)
    assert (await client.get(URL, params=OF_GLM)).json()["rule"] is None


async def test_only_a_model_of_litellm_can_have_a_rule(client, litellm):
    refused = await client.put(URL, params={"model": "chat-auto"}, json=RULE)
    assert (refused.status_code, refused.json()["detail"]) == (400, "LiteLLM has no model named chat-auto")


@pytest.mark.parametrize("up_to", [0, -5, 1.5, "x", True, 10**9])
async def test_a_limit_is_a_number_of_tokens(client, litellm, up_to):
    refused = await client.put(URL, params=OF_GLM, json={"text": [step(up_to, "glm"), step(None, "glm-long")]})
    assert refused.status_code == 422


@pytest.mark.parametrize("role", [GlobalRole.USER])
@pytest.mark.parametrize(
    ("method", "url"), [("GET", URL), ("GET", f"{URL}/models"), ("PUT", URL), ("DELETE", URL), ("POST", CHECK)]
)
async def test_only_super_admins_may_see_and_change_rules(client, db, litellm, role, method, url):
    sign_in(person("HONG", role), db)
    assert (await client.request(method, url, params=OF_GLM, json=RULE)).status_code == 403


async def test_nothing_is_saved_while_litellm_does_not_say_what_it_has(client, db, litellm):
    await client.put(URL, params=OF_GLM, json=RULE)
    litellm.get_model_info.side_effect = OSError("no route")
    for method, url in (("PUT", URL), ("POST", CHECK)):
        refused = await client.request(method, url, params=OF_GLM, json=RULE)
        assert refused.status_code == 502
        assert refused.json()["detail"] == "LiteLLM did not say which models it has. Try again later"
    shown = (await client.get(URL, params=OF_GLM)).json()
    assert shown["rule"]["text"] == RULE["text"]
    assert (shown["models"], shown["max_input"], shown["cautions"]) == (None, {}, [])
    assert (await client.delete(URL, params=OF_GLM)).json()["rule"] is None  # a rule can always be removed


async def test_the_length_is_counted_on_the_server_only_where_somebody_chose_that(client, litellm):
    async def saved(rule):
        return (await client.put(URL, params=OF_GLM, json=rule)).json()["rule"]["count_on_server"]

    unsaid = {k: v for k, v in RULE.items() if k != "count_on_server"}
    assert [await saved(rule) for rule in (unsaid, COUNTED, unsaid)] == [False, True, False]


async def test_a_rule_that_somebody_else_saved_is_not_lost(client, litellm):
    other = {"text": [step(5, "glm-long"), step(None, "glm")], "media": None}

    async def save(rule, **seen):
        return await client.put(URL, params=OF_GLM, json=rule | seen)

    first = (await save(RULE, seen=None)).json()["rule"]
    refused = await save(other, seen=None)  # opened before there was a rule
    assert refused.status_code == 409
    assert refused.json()["detail"] == "ADMIN has saved another rule meanwhile. Look at it before you save yours"
    second = await save(other, seen=first["updated_at"])
    assert second.status_code == 200
    assert (await save(RULE, seen=first["updated_at"])).status_code == 409
    assert (await client.get(URL, params=OF_GLM)).json()["rule"]["text"] == other["text"]

    await client.delete(URL, params=OF_GLM)
    gone = await save(RULE, seen=second.json()["rule"]["updated_at"])
    assert (gone.status_code, gone.json()["detail"]) == (409, "Somebody has removed this rule meanwhile")
    assert (await save(RULE)).status_code == 200  # who does not say what they saw


async def test_the_page_says_which_rules_call_the_model(client, litellm):
    await client.put(URL, params=OF_GLM, json=RULE)
    of_vision = {"text": [step(5, "glm-long"), step(None, "glm-vision")]}
    await client.put(URL, params={"model": "glm-vision"}, json=of_vision)

    async def called_by(model):
        return (await client.get(URL, params={"model": model})).json()["called_by"]

    assert [await called_by(m) for m in ("glm", "glm-long", "glm-vision")] == [[], ["glm", "glm-vision"], ["glm"]]


async def test_the_page_says_how_much_each_model_takes(client, litellm):
    """A name with several entries takes what each of them takes."""
    litellm.get_model_info.return_value = [
        served("glm", max_input_tokens=32768),
        served("glm", max_input_tokens=16384),
        served("glm"),
        served("glm-long", max_input_tokens=None),
        served("glm-vision", max_input_tokens=65536),
        served("org/any/*", max_input_tokens=5),
    ]
    takes = {"glm": 16384, "glm-vision": 65536}
    assert (await client.get(URL, params=OF_GLM)).json()["max_input"] == takes
    assert (await client.put(URL, params=OF_GLM, json=RULE)).json()["max_input"] == takes


async def test_an_odd_number_at_one_model_does_not_take_the_page_down(client, litellm):
    """People type these into LiteLLM's config."""
    odd = {"a": "32768", "b": 1e6, "c": "a lot", "d": [], "e": 0, "f": -1}
    litellm.get_model_info.return_value = [served(name, max_input_tokens=most) for name, most in odd.items()]
    assert (await client.get(URL, params=OF_GLM)).json()["max_input"] == {"a": 32768, "b": 1000000}


async def test_the_list_of_models_says_which_have_a_rule(client, litellm):
    async def with_a_rule():
        litellm.get_model_info.reset_mock()
        found = (await client.get(f"{URL}/models")).json()
        litellm.get_model_info.assert_not_called()  # the list is open all day
        return found

    assert await with_a_rule() == {"models": []}
    for name in ("glm-long", "glm"):
        assert (await client.put(URL, params={"model": name}, json=RULE)).status_code == 200
    assert await with_a_rule() == {"models": ["glm", "glm-long"]}


async def test_checking_saves_nothing(client, litellm):
    assert (await client.post(CHECK, params=OF_GLM, json=RULE)).status_code == 200
    assert (await client.get(URL, params=OF_GLM)).json()["rule"] is None


# ─── The gateway and the users ────────────────────────────────


async def test_the_gateway_gets_the_rules(gateway, client, db, litellm):
    before = (await gateway.get("/api/external/rate-limits")).json()
    assert before["input_rules"] == {}
    await client.put(URL, params=OF_GLM, json=RULE)
    await client.put(URL, params={"model": "glm-vision"}, json={"text": [step(5, "glm"), step(None, "glm-vision")]})
    after = (await gateway.get("/api/external/rate-limits")).json()
    assert after["input_rules"] == {
        "glm": {"text": [[24000, "glm"], [None, "glm-long"]], "media": [[None, "glm-vision"]]},
        "glm-vision": {"text": [[5, "glm"], [None, "glm-vision"]], "media": None},
    }
    assert before.keys() == after.keys()


async def test_the_gateway_gets_where_to_count(gateway, client, db, litellm, monkeypatch):
    async def of_glm():
        return (await gateway.get("/api/external/rate-limits")).json()["input_rules"]["glm"]

    entries = [at("https://a/v1"), at("https://b/v1/"), at("https://a/v1")]
    litellm.get_model_info.return_value = [*entries, served("glm-long"), served("glm-vision")]
    await client.put(URL, params=OF_GLM, json=COUNTED)
    places = [["https://a/v1/messages/count_tokens", "GLM-4.6"], ["https://b/v1/messages/count_tokens", "GLM-4.6"]]
    assert (await of_glm())["count_at"] == places
    monkeypatch.setattr(model_rate_limits, "_served", None)  # as after a start
    monkeypatch.setattr(model_rate_limits, "_read_again_at", float("-inf"))
    litellm.get_model_info.side_effect = httpx.ConnectError("no route")
    assert (await of_glm())["count_at"] is None  # the gateway goes on with those it has
    litellm.get_model_info.side_effect = None
    await client.put(URL, params=OF_GLM, json=RULE)
    assert "count_at" not in await of_glm()


async def test_users_see_who_answers(client, db, litellm, monkeypatch):
    """At once, although the rest of the page comes from a cache."""

    async def cached(*args, **more):
        return {"runtime": {}, "run_ids": []}

    monkeypatch.setattr(models_catalog, "cached_latency", cached)
    await (await db.connection()).run_sync(CustomModelCatalog.__table__.create, checkfirst=True)
    db.add_all(CustomModelCatalog(model_name=name, display_name=name, visible=True) for name in ("glm", "glm-long"))
    await client.put(URL, params=OF_GLM, json=COUNTED)
    sign_in(person("HONG"), db)
    inventory = AsyncMock(return_value=[served(name) for name in ("glm", "glm-long", "glm-vision")])
    monkeypatch.setattr(models_catalog, "read_latency_inventory", inventory)

    async def seen(name):
        return (await client.get(f"/api/models/{name}/summary")).json()["input_rule"]

    assert (await seen("glm"), await seen("glm-long")) == (COUNTED, None)
    inventory.return_value = [served("glm"), served("glm-long")]
    assert await seen("glm") == COUNTED | {"media": [step(None, "glm")]}
    inventory.side_effect = httpx.ConnectError("no route")
    assert await seen("glm") == COUNTED


@pytest.mark.parametrize(
    ("served", "text", "media"),
    [
        ("glm long vision", [(10, "glm"), (20, "long"), (None, "glm")], [(None, "vision")]),
        # The gateway goes on to the next row, and to the called model where there is none.
        ("glm long", [(10, "glm"), (20, "long"), (None, "glm")], [(None, "glm")]),
        ("glm vision", [(None, "glm")], [(None, "vision")]),
        ("long vision", None, None),
        ("glm", None, None),
    ],
)
def test_users_read_what_the_gateway_does(served, text, media):
    def steps(rows):
        return rows and [step(*row) for row in rows]

    rule = steps([(10, "glm"), (20, "long"), (None, "glm")]), steps([(None, "vision")])
    assert in_effect("glm", *rule, set(served.split())) == (text and {"text": steps(text), "media": steps(media)})


# ─── What to mind ─────────────────────────────────────────────


async def cautions(client, rule=RULE, **more):
    answer = await client.post(CHECK, params=OF_GLM | more, json=rule)
    assert answer.status_code == 200, answer.text
    return answer.json()["cautions"]


def of_kind(found, kind):
    return [{k: v for k, v in caution.items() if k != "kind"} for caution in found if caution["kind"] == kind]


async def test_nothing_to_mind_where_the_models_do_not_differ(client, db, litellm):
    await db.execute(text('DELETE FROM "LiteLLM_TeamTable"'))
    alike = {"mode": "chat", "supports_vision": True, "supports_function_calling": True, "access_groups": ["g"]}
    sizes = {"glm": 24000, "glm-long": 24001, "glm-vision": 24000}
    litellm.get_model_info.return_value = [served(name, max_input_tokens=n, **alike) for name, n in sizes.items()]
    assert await cautions(client) == []


async def test_teams_that_lose_long_requests_are_counted(client, db, litellm):
    litellm.get_model_info.return_value = [
        served("glm", access_groups=["small", "both"]),
        served("glm-long", access_groups=["both"]),
        served("glm-vision"),
    ]
    await db.execute(text('DELETE FROM "LiteLLM_TeamTable"'))
    await db.execute(
        text(
            """INSERT INTO "LiteLLM_AccessGroupTable" VALUES
               ('ag', 'AG', '{glm}'), ('all', 'ALL', '{all-proxy-models}')"""
        )
    )
    await db.execute(
        text("""INSERT INTO "LiteLLM_TeamTable" (team_id, models, access_group_ids) VALUES
            ('everything', '{}', NULL), ('everything-too', NULL, NULL), ('all', '{all-proxy-models}', '{}'),
            ('by-name', '{glm}', '{}'), ('by-group', '{small}', NULL), ('by-both', '{both}', '{}'),
            ('inherits', '{no-default-models}', '{ag}'), ('inherits-all', '{no-default-models}', '{all}'),
            ('names-both', '{glm,glm-long}', NULL), ('neither', '{glm-long}', NULL),
            ('nothing', '{no-default-models}', '{}')
        """)
    )
    found = of_kind(await cautions(client), "teams")
    # Without the long one: by-name, by-group, inherits. Without the one for images also by-both and names-both.
    assert found == [{"model": "glm-long", "count": 3}, {"model": "glm-vision", "count": 5}]

    async def may_use(model):  # as the assignments tab shows them
        return (await client.get("/api/admin/teams", params={"model_name": model, "page_size": 100})).json()["teams"]

    teams = {model: {t["team_id"] for t in await may_use(model)} for model in ("glm", "glm-long", "glm-vision")}
    assert [len(teams["glm"] - teams[model]) for model in ("glm-long", "glm-vision")] == [3, 5]


async def test_people_that_lose_long_requests_are_counted(client, db, litellm):
    """Those with models of their own, for their personal keys."""
    litellm.get_model_info.return_value = [
        served("glm", access_groups=["small", "both"]),
        served("glm-long", access_groups=["both"]),
        served("glm-vision"),
    ]
    await db.execute(
        text("""INSERT INTO "LiteLLM_UserTable" (user_id, models) VALUES
            ('NEVER', '{}'), ('NULL', NULL), ('NONE', '{no-default-models}'), ('ALL', '{all-proxy-models}'),
            ('NAME', '{glm}'), ('GROUP', '{small}'), ('BOTH', '{both}'), ('NAMES', '{glm,glm-long}'),
            ('OTHER', '{glm-long}'), ('MORE', '{small,all-proxy-models}')
        """)
    )
    # Without the long one: NAME, GROUP. Without the one for images also BOTH and NAMES.
    want = [{"model": "glm-long", "count": 2}, {"model": "glm-vision", "count": 4}]
    assert of_kind(await cautions(client), "people") == want


async def test_the_teams_of_all_models_are_counted_at_once(client, db, litellm):
    litellm.get_model_info.return_value = [served(f"m{i}") for i in range(9)] + [served("glm")]
    rule = {"text": [step(i + 1, f"m{i}") for i in range(4)] + [step(None, "m4")]}
    rule["media"] = [step(i + 1, f"m{i + 5}") for i in range(4)] + [step(None, "glm")]
    asked = []
    connection = (await db.connection()).sync_connection
    event.listen(connection, "before_cursor_execute", lambda *args: asked.append(args[2]))
    await cautions(client, rule)
    assert len([statement for statement in asked if "LiteLLM_TeamTable" in statement]) == 1


async def test_groups_that_have_the_called_model_only(client, litellm):
    litellm.get_model_info.return_value = [
        served("glm", access_groups=["b", "a"]),
        served("glm", access_groups=["c"]),
        served("glm-long", access_groups=["a", "z"]),
        served("glm-vision", access_groups=["a", "b", "c"]),
    ]
    assert of_kind(await cautions(client), "groups") == [{"model": "glm-long", "groups": ["b", "c"]}]


async def test_a_row_longer_than_its_model_takes(client, litellm):
    litellm.get_model_info.return_value = [
        served("glm", max_input_tokens=32000),
        served("glm", max_input_tokens=16000),
        served("glm-long"),
        served("glm-vision", max_input_tokens=5),
    ]
    found = of_kind(await cautions(client), "over_limit")
    assert found == [{"model": "glm", "up_to": 24000, "max_input": 16000}]
    more = {"text": RULE["text"], "media": [step(6, "glm-vision"), step(None, "glm-long")]}
    found = of_kind(await cautions(client, more), "over_limit")
    assert found[1:] == [{"model": "glm-vision", "up_to": 6, "max_input": 5}]


async def test_the_same_is_said_once(client, litellm):
    litellm.get_model_info.return_value = [served("glm", max_input_tokens=9), served("glm-long"), served("glm-vision")]
    both = {"text": [step(10, "glm"), step(None, "glm-long")], "media": [step(10, "glm"), step(None, "glm-vision")]}
    assert of_kind(await cautions(client, both), "over_limit") == [{"model": "glm", "up_to": 10, "max_input": 9}]


@pytest.mark.parametrize(("most", "told"), [(8000, True), (24000, True), (24001, False), (None, False)])
async def test_a_last_row_whose_model_takes_less_than_the_row_before(client, litellm, most, told):
    litellm.get_model_info.return_value = [
        served("glm"),
        served("glm-long", max_input_tokens=most),
        served("glm-vision", max_input_tokens=1),  # no row before it
    ]
    want = [{"model": "glm-long", "above": 24000, "max_input": most}] if told else []
    assert of_kind(await cautions(client), "too_small") == want


async def test_models_that_are_not_said_to_take_images(client, litellm):
    def with_vision(*names):
        litellm.get_model_info.return_value = [
            served(name, supports_vision=name in names or None) for name in ("glm", "glm-long", "glm-vision")
        ]

    with_vision("glm")
    assert of_kind(await cautions(client), "not_for_images") == [{"model": "glm-vision"}]
    assert of_kind(await cautions(client), "images_lost") == []
    without = RULE | {"media": None}
    assert of_kind(await cautions(client, without), "images_lost") == [{"model": "glm-long"}]
    with_vision("glm-vision")
    assert of_kind(await cautions(client), "not_for_images") == []
    assert of_kind(await cautions(client, without), "images_lost") == []


async def test_models_of_another_kind(client, litellm):
    litellm.get_model_info.return_value = [
        served("glm", mode="chat", supports_function_calling=True),
        served("glm-long", mode="embedding", supports_function_calling=True),
        served("glm-vision", mode=None, supports_function_calling=False),
    ]
    found = await cautions(client)
    assert of_kind(found, "mode") == [{"model": "glm-long", "mode": "embedding", "called_mode": "chat"}]
    assert of_kind(found, "no_tools") == [{"model": "glm-vision"}]


async def test_a_model_that_is_gone_is_told(client, litellm):
    await client.put(URL, params=OF_GLM, json=RULE)

    async def shown():
        return (await client.get(URL, params=OF_GLM)).json()["cautions"]

    litellm.get_model_info.return_value = [served("glm"), served("glm-vision", supports_vision=True)]
    assert of_kind(await shown(), "gone") == [{"model": "glm-long"}]
    litellm.get_model_info.return_value = [served("glm-long"), served("glm-vision")]
    assert await shown() == [{"kind": "unused", "model": "glm"}]


# ─── Counting on the server ───────────────────────────────────


def at(api_base, model="hosted_vllm/GLM-4.6", name="glm", **params):
    return served(name) | {"litellm_params": {"model": model, "api_base": api_base, **params}}


@pytest.mark.parametrize(
    ("entry", "place"),
    [
        (at("https://x/glm/v1"), ["https://x/glm/v1/messages/count_tokens", "GLM-4.6"]),
        (at("http://x:8000/v1/", "openai/org/glm"), ["http://x:8000/v1/messages/count_tokens", "org/glm"]),
        (at("https://x/v1", "GLM", custom_llm_provider="hosted_vllm"), ["https://x/v1/messages/count_tokens", "GLM"]),
        (
            at("https://x/v1", "openai/GLM", custom_llm_provider="openai"),
            ["https://x/v1/messages/count_tokens", "GLM"],
        ),
        # Secrets in an address stay with LiteLLM.
        (at("https://me:pw@x/v1?key=1"), ["https://x/v1/messages/count_tokens", "GLM-4.6"]),
        (at("https://x/v1", "anthropic/claude"), None),
        (at("https://x/v1", "GLM"), None),
        (at(None), None),
        (at("os.environ/GLM_BASE"), None),
        (at("ftp://x/v1"), None),
        (at("https://x/v1", name="other"), None),
        (served("glm") | {"litellm_params": None}, None),
    ],
)
def test_only_a_model_server_with_an_address_can_count(entry, place):
    assert where_to_count("glm", [entry]) == ([place] if place else [])


@pytest.fixture
def servers(monkeypatch):
    """Model servers by host: what each answers. ``asked`` is what they got."""
    real, answers, asked = httpx.AsyncClient, {}, []

    async def handler(request):
        asked.append((str(request.url), json.loads(request.content)))
        answer = answers[request.url.host]
        if isinstance(answer, Exception):
            raise answer
        if answer is None:
            await asyncio.sleep(60)
        return answer

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(input_rules.httpx, "AsyncClient", lambda **more: real(**more | {"transport": transport}))
    monkeypatch.setattr(input_rules, "_COUNT_TIMEOUT", 0.05)
    answers["asked"] = asked
    return answers


@pytest.mark.parametrize(
    ("answers", "told"),
    [
        ([httpx.Response(200, json={"input_tokens": 3})], False),
        ([httpx.Response(404), httpx.Response(200, json={"input_tokens": 3})], False),
        ([httpx.Response(401, json={"error": "Unauthorized"})], True),
        ([httpx.Response(200, json={"detail": "ok"})], True),
        ([httpx.Response(200, text="<html>")], True),
        ([httpx.Response(200, json=[3])], True),
        ([httpx.ConnectError("no route"), None], True),
        ([], True),
    ],
)
async def test_a_server_that_does_not_count_is_told_before_saving(client, litellm, servers, answers, told):
    bases = {f"s{n}": answer for n, answer in enumerate(answers)}
    servers |= bases
    entries = [at(f"https://{host}/v1") for host in bases] or [served("glm")]
    litellm.get_model_info.return_value = [*entries, served("glm-long"), served("glm-vision")]
    assert ({"kind": "not_counted", "model": "glm"} in await cautions(client, COUNTED)) is told
    one_word = {"model": "GLM-4.6", "messages": [{"role": "user", "content": "hi"}]}
    assert sorted(servers["asked"]) == [(f"https://{host}/v1/messages/count_tokens", one_word) for host in bases]


async def test_nobody_is_asked_for_a_rule_that_guesses_or_for_looking_at_one(client, litellm, servers):
    litellm.get_model_info.return_value = [at("https://s0/v1"), served("glm-long"), served("glm-vision")]
    assert of_kind(await cautions(client, RULE), "not_counted") == []
    shown = (await client.put(URL, params=OF_GLM, json=COUNTED)).json()
    assert shown["cautions"] == (await client.get(URL, params=OF_GLM)).json()["cautions"]
    assert of_kind(shown["cautions"], "not_counted") == []
    assert servers["asked"] == []

    litellm.get_model_info.return_value[0] = served("glm")  # without an address nobody needs to ask
    shown = (await client.get(URL, params=OF_GLM)).json()
    assert of_kind(shown["cautions"], "not_counted") == [{"model": "glm"}]

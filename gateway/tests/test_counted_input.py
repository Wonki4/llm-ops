"""The length of an input as the model server counts it, for the rules that ask it. Backend, LiteLLM and the model
servers are played."""

import asyncio
import json
import threading

import httpx
import pytest
from limit_state import CHAT, call

from app import input_rules, metering
from app.limit_rules import hash_key

URL = "https://glm-a/v1/messages/count_tokens"
OTHER = "https://glm-b/v1/messages/count_tokens"
GUESSED = ("A", "375; by=estimate")
IMAGE = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 4000}}


class Servers:
    """Model servers whose tokenizer takes every character for a token, as most do with digits."""

    def __init__(self):
        self.asked: list[httpx.Request] = []
        self.answers = {}  # by host, instead of the count
        self.now = 1000.0
        self.takes = 0.0  # seconds for an answer

    @property
    def texts(self):
        return [json.loads(request.content)["messages"][0]["content"] for request in self.asked]

    async def answer(self, request):
        self.asked.append(request)
        answer = self.answers.get(request.url.host)
        if isinstance(answer, Exception):
            raise answer
        await asyncio.sleep(60 if answer == "never" else self.takes)
        return answer or httpx.Response(200, json={"input_tokens": len(self.texts[-1])})


@pytest.fixture(autouse=True)
def servers(upstreams, monkeypatch):
    """A takes 1,000 tokens, B what is longer, C all with an image. The server of A counts."""
    rule = {"text": [[1000, "A"], [None, "B"]], "media": [[2000, "C"], [None, "B"]], "count_at": [[URL, "GLM"]]}
    upstreams.backend.rules, upstreams.backend.input_rules = [], {"A": rule}
    upstreams.backend.names = {"models": ["A", "B", "C"], "by_deployment_id": {}, "by_target": {}}
    played, others = Servers(), upstreams.handler

    async def handler(request):
        return await played.answer(request) if request.url.host.startswith("glm-") else others(request)

    upstreams.handler = handler
    monkeypatch.setattr(input_rules, "monotonic", lambda: played.now)
    monkeypatch.setattr(input_rules, "_COUNT_TIMEOUT", 0.05)
    input_rules.forget()
    yield played
    input_rules.forget()


def saying(text, **more):
    return {"model": "A", "messages": [{"role": "user", "content": text}], **more}


async def chosen(body, path="/v1/chat/completions", **more):
    """The model that answered, and how long the gateway took the input for."""
    answer = await call(path, body, **more)
    assert answer.status_code == 200, answer.text
    return answer.headers["x-gateway-model"], answer.headers["x-gateway-input-tokens"]


# ─── What the server says counts ──────────────────────────────


async def test_the_server_says_how_long_the_input_is(servers):
    """By its characters this one has 375 tokens."""
    assert await chosen(saying("1" * 1500)) == ("B", "1500; by=server")
    [asked] = servers.asked
    assert (asked.method, str(asked.url)) == ("POST", URL)
    assert json.loads(asked.content) == {"model": "GLM", "messages": [{"role": "user", "content": "1" * 1500}]}
    assert "authorization" not in asked.headers  # the key is one of LiteLLM's


async def test_a_count_may_also_be_lower(servers):
    servers.answers["glm-a"] = httpx.Response(200, json={"input_tokens": 1000})
    assert await chosen(saying("가" * 2000)) == ("A", "1000; by=server")


@pytest.mark.parametrize(
    ("path", "body", "text"),
    [
        ("chat/completions", {"messages": [{"role": "user", "content": "1" * 1500}]}, "1" * 1500),
        ("completions", {"prompt": "1" * 1500}, "1" * 1500),
        ("completions", {"prompt": ["1" * 1500, "2"]}, "1" * 1500),
        ("messages", {"messages": [{"role": "user", "content": "1" * 1500}], "system": "2"}, "2" + "1" * 1500),
        ("responses", {"input": "1" * 1500, "instructions": "2"}, "2" + "1" * 1500),
        ("chat/completions", {"messages": [], "tools": [{"name": "1" * 1500}]}, '[{"name": "' + "1" * 1500 + '"}]'),
    ],
)
async def test_all_text_is_counted_whatever_the_path(servers, path, body, text):
    model, _ = await chosen({"model": "A"} | body, f"/v1/{path}")
    assert model == "B"
    assert sorted(servers.texts[0]) == sorted(text)


async def test_each_message_after_the_first_has_marks_of_its_own():
    messages = [{"role": "user", "content": "1" * 300}] * 4
    assert await chosen({"model": "A", "messages": messages}) == ("B", "1215; by=server")


async def test_images_stay_here(servers):
    content = [{"type": "text", "text": "1" * 1500}, IMAGE, IMAGE]
    assert await chosen(saying(content)) == ("B", "3500; by=server")
    assert servers.texts == ["1" * 1500]


async def test_a_text_that_is_no_text_is_counted_too(servers):
    raw = json.dumps(saying("1" * 1500 + "\ud800")).encode()
    answer = await call(content=raw)
    assert answer.headers["x-gateway-input-tokens"] == "1501; by=server"


async def test_a_large_input_is_counted(upstreams, servers):
    upstreams.backend.input_rules["A"]["text"][0][0] = 200_000
    assert await chosen(saying("1" * 300_000)) == ("B", "300000; by=server")


async def test_a_large_question_is_written_aside(upstreams, servers, monkeypatch):
    upstreams.backend.input_rules["A"]["text"][0][0] = 200_000
    threads, write = [], input_rules._question
    monkeypatch.setattr(input_rules, "_question", lambda *a: threads.append(threading.current_thread()) or write(*a))
    await call(body=saying("1" * 300_000))
    await call(body=saying("1" * 200_001))
    assert [thread is not threading.main_thread() for thread in threads] == [True, False]


@pytest.mark.parametrize(
    ("text", "model", "asked"), [("1" * 2500, "C", True), ("a" * 20_000, "B", True), ("a" * 50_000, "B", False)]
)
async def test_a_rule_with_three_rows(upstreams, servers, text, model, asked):
    """Only what is far longer than the longest limit is clear."""
    upstreams.backend.input_rules["A"]["text"] = [[1000, "A"], [3000, "C"], [None, "B"]]
    assert (await chosen(saying(text)))[0] == model
    assert bool(servers.asked) == asked


async def test_what_the_model_finds_too_long_still_goes_to_the_next_one(upstreams):
    def answer(request):
        if json.loads(request.content)["model"] == "A":
            return httpx.Response(400, json={"error": {"message": "litellm.ContextWindowExceededError"}})
        return httpx.Response(200, json={"choices": []})

    upstreams.answer = answer
    upstreams.backend.input_rules["A"]["text"][0][0] = 1600
    assert await chosen(saying("1" * 1601)) == ("B", "1601; by=server")
    assert await chosen(saying("a " * 800 + "b")) == ("B", "1601; by=server")
    upstreams.backend.input_rules["A"]["text"][0][0] = 1000


# ─── When nobody is asked ─────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "asked"),
    [
        ("1" * 1000, False),  # no text has more tokens than bytes
        ("1" * 1001, True),
        ("가" * 333, False),
        ("가" * 334, True),
        ("a" * 16_000, True),
        ("a" * 16_004, False),  # four times as long as A takes
    ],
)
async def test_what_is_clear_without_it_is_not_counted(servers, text, asked):
    model, length = await chosen(saying(text))
    assert (len(servers.asked), length.endswith("by=server")) == (asked, asked)
    if not asked:
        assert model == ("A" if len(text) <= 1000 else "B")


async def test_short_text_in_many_messages_is_not_clear(servers):
    await chosen({"model": "A", "messages": [{"role": "user", "content": "1"}] * 200})
    assert len(servers.asked) == 1


async def test_nobody_is_asked_where_the_length_decides_nothing(upstreams, servers):
    upstreams.backend.input_rules["A"]["media"] = [[None, "C"]]
    assert await chosen(saying([{"type": "text", "text": "1" * 1500}, IMAGE])) == ("C", "1375; by=estimate")
    assert servers.asked == []


@pytest.mark.parametrize("count_at", [None, []])
async def test_a_rule_that_does_not_ask_guesses(upstreams, servers, count_at):
    """None is a rule of a backend from before."""
    rule = upstreams.backend.input_rules["A"]
    del rule["count_at"]
    if count_at is not None:
        rule["count_at"] = count_at
    assert await chosen(saying("1" * 1500)) == GUESSED
    assert servers.asked == []


async def test_a_key_that_nobody_knows_makes_no_work_for_the_server(upstreams, servers):
    """Whether it may call at all is for LiteLLM to say, later on."""
    upstreams.backend.owners[hash_key("sk-hong")] = None
    assert await chosen(saying("1" * 1500)) == GUESSED
    assert servers.asked == []


@pytest.mark.parametrize("status", [401, 403, 429])
async def test_a_key_that_was_just_refused_makes_no_more_work(upstreams, servers, status):
    """Otherwise somebody over their RPM or budget could keep the server busy all the same."""
    takes = upstreams.answer
    upstreams.answer = lambda request: httpx.Response(status, json={"error": {"message": "no"}})
    lengths = [(await call(body=saying("1" * 1500))).headers["x-gateway-input-tokens"] for _ in range(3)]
    assert lengths == ["1500; by=server", "375; by=estimate", "375; by=estimate"]
    upstreams.answer = takes
    assert await chosen(saying("1" * 1500), headers={"x-api-key": "sk-other"}) == ("B", "1500; by=server")
    servers.now += 9
    assert await chosen(saying("1" * 1500)) == GUESSED
    servers.now += 1
    assert await chosen(saying("1" * 1500)) == ("B", "1500; by=server")


@pytest.mark.parametrize("status", [400, 404, 500])
async def test_other_failures_do_not_stop_the_counting(upstreams, servers, status):
    """One key may serve many people. The mistake of one shall not make all of them guess."""
    upstreams.answer = lambda request: httpx.Response(status, json={"error": {"message": "no"}})
    for _ in range(3):
        await call(body=saying("1" * 1500))
    assert len(servers.asked) == 3


async def test_what_the_gateway_itself_refuses_is_counted_once(servers, redis, monkeypatch):
    """Whatever the reason. No limit has seen the request, so nothing else would end this."""
    deep = []
    for _ in range(200_000):
        deep = [deep]
    monkeypatch.setattr(metering, "with_stream_usage", lambda *_: deep)
    answers = [await call(body=saying("1" * 1500)) for _ in range(3)]
    assert [(answer.status_code, answer.json()["error"]["code"]) for answer in answers] == [(400, "invalid_json")] * 3
    assert len(servers.asked) == 1


async def test_a_short_request_that_was_refused_does_not_stop_the_counting(upstreams, servers):
    takes = upstreams.answer
    upstreams.answer = lambda request: httpx.Response(403, json={"error": {"message": "no"}})
    await call(body=saying("hi"))
    upstreams.answer = takes
    assert await chosen(saying("1" * 1500)) == ("B", "1500; by=server")


@pytest.mark.parametrize(
    "more", [{"kv_transfer_params": {"do_remote_decode": True}}, {"fallbacks": [f"m{n}" for n in range(100)]}]
)
async def test_what_the_gateway_refuses_whatever_its_length_is_not_counted(servers, more):
    """It costs no request of the RPM."""
    await call(body=saying("1" * 1500, **more))
    assert servers.asked == []


async def test_refused_keys_take_up_little_room(monkeypatch):
    monkeypatch.setattr(input_rules, "_MAX_KEYS", 3)
    for n in range(10):
        input_rules.pause(f"sk-{n}")
        assert len(input_rules._paused_until) <= 3


async def test_a_server_counts_only_so_many_at_once(servers):
    """It has one thread for this and for the requests it answers. The others do not wait."""
    servers.takes = 0.02
    found = await asyncio.gather(*(chosen(saying("1" * 1500)) for _ in range(20)))
    assert (found.count(("B", "1500; by=server")), found.count(GUESSED)) == (4, 16)
    assert len(servers.asked) == 4


@pytest.mark.parametrize("status", [200, 400])
async def test_whoever_has_an_answer_makes_room(servers, status):
    servers.answers["glm-a"] = httpx.Response(status, json={"input_tokens": 5})
    for _ in range(20):
        await chosen(saying("1" * 1500))
    assert len(servers.asked) == 20


async def test_a_model_without_a_rule_has_no_length(servers):
    answer = await call(body=CHAT | {"model": "B"})
    assert "x-gateway-input-tokens" not in answer.headers
    assert servers.asked == []


# ─── When it does not answer ──────────────────────────────────


@pytest.mark.parametrize(
    "answer",
    [
        httpx.ConnectError("no route"),
        httpx.ConnectTimeout("no route"),
        *(httpx.Response(status, json={"input_tokens": 1}) for status in (302, 401, 404, 429, 500, 503)),
        httpx.Response(200, text="<html>"),
        *(httpx.Response(200, json=body) for body in ({}, [5], {"input_tokens": "5"}, {"input_tokens": -1})),
        httpx.Response(200, json={"input_tokens": True}),
    ],
    ids=repr,
)
async def test_the_length_is_guessed_and_the_server_left_alone_for_a_while(servers, answer):
    servers.answers["glm-a"] = answer
    assert await chosen(saying("1" * 1500)) == GUESSED
    del servers.answers["glm-a"]
    servers.now += 29
    assert await chosen(saying("1" * 1500)) == GUESSED
    assert len(servers.asked) == 1
    servers.now += 1
    assert await chosen(saying("1" * 1500)) == ("B", "1500; by=server")


@pytest.mark.parametrize("status", [400, 413, 422])
async def test_an_input_that_it_refuses_says_nothing_about_the_next_one(servers, status):
    servers.answers["glm-a"] = httpx.Response(status, json={"error": {"message": "too long"}})
    assert await chosen(saying("1" * 1500)) == GUESSED
    del servers.answers["glm-a"]
    assert await chosen(saying("1" * 1500)) == ("B", "1500; by=server")


@pytest.mark.parametrize("late", ["never", httpx.ReadTimeout("slow")], ids=repr)
async def test_one_late_answer_is_the_fault_of_the_input(upstreams, servers, late):
    """A very long input takes its time. That is no reason to guess for everybody else."""
    servers.answers["glm-a"] = late
    assert await chosen(saying("1" * 1500)) == GUESSED
    del servers.answers["glm-a"]
    assert await chosen(saying("1" * 1500)) == GUESSED  # whoever sent it waits, and does it no second time
    assert await chosen(saying("1" * 1500), headers={"x-api-key": "sk-other"}) == ("B", "1500; by=server")
    servers.now += 10
    assert await chosen(saying("1" * 1500)) == ("B", "1500; by=server")


async def test_one_key_alone_does_not_stop_the_counting_for_others(servers):
    servers.answers["glm-a"] = "never"
    for _ in range(3):
        assert await asyncio.gather(*(chosen(saying("1" * 1500)) for _ in range(4))) == [GUESSED] * 4
        servers.now += 10
    assert len(servers.asked) == 12
    del servers.answers["glm-a"]
    assert await chosen(saying("1" * 1500), headers={"x-api-key": "sk-other"}) == ("B", "1500; by=server")


async def test_when_no_answer_comes_in_time_again_and_again_it_is_the_server(servers):
    async def ask(n):
        return await chosen(saying("1" * 1500), headers={"x-api-key": f"sk-{n}"})

    servers.answers["glm-a"] = "never"
    for n in range(5):
        assert await ask(n) == GUESSED
    assert len(servers.asked) == 3
    servers.now += 30
    assert (await ask(5), await ask(6), len(servers.asked)) == (GUESSED, GUESSED, 4)  # one is enough to see it again
    del servers.answers["glm-a"]
    servers.now += 30
    assert await ask(7) == ("B", "1500; by=server")
    servers.answers["glm-a"] = "never"
    await ask(8), await ask(9)
    del servers.answers["glm-a"]
    assert await ask(10) == ("B", "1500; by=server")


async def test_a_name_that_a_server_does_not_have_says_nothing_about_its_others(upstreams, servers):
    """One address may have many models behind it."""
    rule = {"text": [[1000, "C"], [None, "B"]], "media": None, "count_at": [[URL, "gone"]]}
    upstreams.backend.input_rules["C"] = rule
    count = servers.answer

    async def answer(request):
        if json.loads(request.content)["model"] == "gone":
            return httpx.Response(404)
        return await count(request)

    servers.answer = answer
    await call(body=saying("1" * 1500) | {"model": "C"})
    assert await chosen(saying("1" * 1500)) == ("B", "1500; by=server")


async def test_a_server_that_does_not_count_is_logged_once(servers, caplog):
    async def fails():
        servers.answers["glm-a"] = httpx.Response(503)
        for _ in range(3):
            servers.now += 30
            await call(body=saying("1" * 1500))
        return [r.getMessage() for r in caplog.records if "does not count tokens" in r.getMessage()]

    assert len(await fails()) == 1
    del servers.answers["glm-a"]
    servers.now += 30
    await call(body=saying("1" * 1500))
    said = await fails()
    assert len(said) == 2
    assert URL in said[0] and "503" in said[0]


async def test_all_servers_of_the_model_share_the_work(upstreams, servers):
    upstreams.backend.input_rules["A"]["count_at"] = [[URL, "GLM"], [OTHER, "GLM-b"]]
    for _ in range(40):
        await call(body=saying("1" * 1500))
    assert {request.url.host for request in servers.asked} == {"glm-a", "glm-b"}


async def test_another_server_of_the_model_is_asked_meanwhile(upstreams, servers):
    upstreams.backend.input_rules["A"]["count_at"] = [[URL, "GLM"], [OTHER, "GLM-b"]]
    servers.answers["glm-a"] = httpx.Response(503)
    for _ in range(40):  # which one is asked is left to chance
        await call(body=saying("1" * 1500))
    hosts = [request.url.host for request in servers.asked]
    assert (hosts.count("glm-a"), hosts.count("glm-b")) == (1, 39)
    assert json.loads(servers.asked[-1].content)["model"] == "GLM-b"

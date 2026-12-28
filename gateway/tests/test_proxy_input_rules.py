"""Models chosen by the input, through the gateway: backend, LiteLLM and the model servers are played."""

import json
from urllib.parse import unquote

import httpx
import pytest
from limit_state import CHAT, DONE, HELLO, LAST, MONTH, USAGE, budget, call, leave, rule, streaming

from app import metering, spend
from app.config import settings
from app.shards import name, part_of

DOLLAR = 10**9
ON_B = 1_620_000_000  # what USAGE costs there
IMAGE = {"type": "image_url", "image_url": {"url": "https://x/a.png"}}
TOO_LONG = "litellm.ContextWindowExceededError: This model's maximum context length is 1000 tokens."


def asking(length=1, model="A", **more):
    return {"model": model, "messages": [{"role": "user", "content": "a" * 4 * length}], "max_tokens": 50, **more}


def error(status, message):
    return httpx.Response(status, json={"error": {"message": message, "type": "invalid_request_error"}})


@pytest.fixture(autouse=True)
def ruled(upstreams):
    """A takes 1,000 tokens, B what is longer, C all with an image."""
    backend = upstreams.backend
    backend.rules, backend.input_rules = [], {"A": {"text": [[1000, "A"], [None, "B"]], "media": [[None, "C"]]}}
    ids = {"a1": "A", "b1": "B", "c1": "C"}
    backend.names = {"models": ["A", "B", "C", "D"], "by_deployment_id": ids, "by_target": {}}
    backend.prices = {"a1": [0.01, 0.1, 0.001, 0.02], "b1": [0.02, 0.2, 0.002, 0.04]}
    return upstreams


@pytest.fixture
def small(upstreams):
    """A says that every input is too long. The others answer."""

    def answer(request):
        model = json.loads(request.content)["model"]
        if model == "A":
            return error(400, TOO_LONG)
        headers = {"x-litellm-model-id": f"{model.lower()}1"}
        return httpx.Response(200, headers=headers, json={"choices": [], "usage": USAGE})

    upstreams.answer = answer
    return upstreams


def models_sent(upstreams):
    return [json.loads(request.content)["model"] for request in upstreams.sent]


async def fields(redis, pattern, field):
    return {k: int(await redis.hget(k, field) or 0) for k in await redis.keys(pattern)}


async def held(redis):
    """All that is held for calls in progress."""
    found = {}
    for key in await redis.keys("*held:*"):
        found |= {field: int(value) for field, value in (await redis.hgetall(key)).items() if int(value)}
    return found


# ─── Which one is called ──────────────────────────────────────


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("path", "field"),
    [("chat/completions", "messages"), ("messages", "messages"), ("completions", "prompt"), ("responses", "input")],
)
async def test_the_input_says_which_model_is_called(upstreams, path, field, stream):
    if stream:
        _, upstreams.answer = streaming(HELLO, DONE, LAST)
    for length, model in ((1, "A"), (1001, "B")):
        text = "a" * 4 * length
        body = {"model": "A", field: [{"role": "user", "content": text}] if field == "messages" else text}
        body |= {"max_tokens": 5, "stream": stream, "metadata": {"한글": 1.5}}
        answer = await call(f"/v1/{path}", body)
        assert answer.status_code == 200
        assert answer.headers["x-gateway-model"] == model
        sent = upstreams.sent[-1]
        assert json.loads(sent.content) == body | {"model": model}
        assert int(sent.headers["content-length"]) == len(sent.content)


async def test_images_go_to_the_model_that_reads_them(upstreams):
    body = CHAT | {"messages": [{"role": "user", "content": [{"type": "text", "text": "what is it?"}, IMAGE]}]}
    assert (await call(body=body)).headers["x-gateway-model"] == "C"
    assert models_sent(upstreams) == ["C"]


async def test_a_model_without_a_rule_goes_on_as_it_came(upstreams):
    raw = b'{ "model":"D",  "messages": [] }'
    answer = await call(content=raw)
    assert upstreams.sent[0].content == raw
    assert "x-gateway-model" not in answer.headers


async def test_the_called_model_gets_the_request_as_it_came(upstreams):
    raw = b'{ "model":"A",  "messages": [] }'
    assert (await call(content=raw)).headers["x-gateway-model"] == "A"
    assert upstreams.sent[0].content == raw


@pytest.mark.parametrize("path", ["/v1/chat/completions?model=A", "/v1/messages/count_tokens", "/v1/embeddings"])
async def test_other_requests_go_on_as_they_came(upstreams, path):
    answer = await call(path, asking(1001))
    assert models_sent(upstreams) == ["A"]
    assert "x-gateway-model" not in answer.headers


@pytest.mark.parametrize("path", ["/v1/embeddings/../chat/completions", "/v1/chat/completions/", "/v1/./messages"])
async def test_it_is_the_path_litellm_gets_that_counts(upstreams, path):
    answer = await call(path, asking(1001))
    assert models_sent(upstreams) == ["B"]
    assert answer.headers["x-gateway-model"] == "B"


async def test_a_name_that_no_header_can_have_is_said_in_another_way(upstreams):
    odd = "모델 \n: 긴 글"
    upstreams.backend.names["models"].append(odd)
    upstreams.backend.input_rules["A"]["text"][1][1] = odd
    answer = await call(body=asking(1001))
    assert answer.status_code == 200
    assert unquote(answer.headers["x-gateway-model"]) == odd
    assert models_sent(upstreams) == [odd]


async def test_a_name_that_a_header_can_have_is_said_as_it_is(upstreams):
    plain = "org/glm-4.6+fp8 (long), v2: \"beta\"; a=b"
    upstreams.backend.names["models"].append(plain)
    upstreams.backend.input_rules["A"]["text"][1][1] = plain
    assert (await call(body=asking(1001))).headers["x-gateway-model"] == plain


async def test_only_paths_with_rules_ask_the_backend_for_them(upstreams):
    """Without Redis nothing else needs the backend."""
    assert not settings.redis_url
    await call("/v1/embeddings", asking())
    assert upstreams.backend.asked == 0
    for _ in range(3):
        await call(body=asking())
    assert (upstreams.backend.asked_rules, upstreams.backend.asked_owners) == (1, [])


async def test_a_backend_that_is_away_stops_nothing(upstreams):
    upstreams.backend.hangs = True
    assert (await call(body=asking(1001))).status_code == 200
    assert models_sent(upstreams) == ["A"]


# ─── Too long all the same ────────────────────────────────────


@pytest.mark.parametrize("stream", [False, True])
async def test_what_is_too_long_goes_to_the_next_model(small, stream):
    answer = await call(body=asking(stream=stream))
    assert answer.status_code == 200
    assert answer.headers["x-gateway-model"] == "B"
    assert models_sent(small) == ["A", "B"]


async def test_the_last_model_has_the_last_word(upstreams):
    upstreams.answer = lambda request: error(400, TOO_LONG + json.loads(request.content)["model"])
    answer = await call(body=asking())
    assert answer.status_code == 400
    assert answer.json()["error"]["message"] == TOO_LONG + "B"
    assert answer.headers["x-gateway-model"] == "B"
    assert models_sent(upstreams) == ["A", "B"]


@pytest.mark.parametrize(
    ("status", "message"),
    [(400, "this model takes no images"), (429, TOO_LONG), (500, TOO_LONG), (401, "no key"), (200, TOO_LONG)],
)
async def test_nothing_else_goes_to_the_next_model(upstreams, status, message):
    upstreams.answer = lambda request: error(status, message)
    assert (await call(body=asking())).status_code == status
    assert models_sent(upstreams) == ["A"]


@pytest.mark.parametrize("status", [401, 403])
async def test_who_may_not_use_the_next_model_hears_that_the_input_is_too_long(upstreams, status):
    """As without a rule. Tools shorten a conversation when they read it."""
    say = {"A": error(400, TOO_LONG + "A"), "B": error(status, "key not allowed to access model B")}
    upstreams.answer = lambda request: say[json.loads(request.content)["model"]]
    answer = await call(body=asking())
    assert (answer.status_code, answer.json()["error"]["message"]) == (400, TOO_LONG + "A")
    assert answer.headers["x-gateway-model"] == "A"
    assert models_sent(upstreams) == ["A", "B"]


async def test_a_model_without_a_rule_is_called_once(small):
    small.backend.input_rules = {}
    assert (await call(body=asking())).status_code == 400
    assert models_sent(small) == ["A"]


async def test_an_unreachable_litellm_is_asked_once(upstreams):
    def away(request):
        raise httpx.ConnectError("no route")

    upstreams.answer = away
    answer = await call(body=asking())
    assert (answer.status_code, answer.headers["x-gateway-model"]) == (502, "A")
    assert len(upstreams.sent) == 1


# ─── Limits and money ─────────────────────────────────────────


async def test_the_model_that_is_called_counts(upstreams, redis):
    upstreams.backend.rules = [rule("user", 5, 10_000), rule("user", 1, 10_000, "B")]
    assert (await call(body=asking(1001))).status_code == 200
    refused = await call(body=asking(1001))
    assert refused.status_code == 429
    assert "model B" in refused.json()["error"]["message"]
    assert refused.headers["x-gateway-model"] == "B"
    assert (await call(body=asking())).headers["x-gateway-model"] == "A"


async def test_a_refused_try_costs_a_request_and_nothing_else(small, redis):
    small.backend.rules = [rule("user", 5, 10_000, model) for model in ("A", "B", "*")]
    small.backend.budgets = [budget("user", 10 * DOLLAR, model) for model in ("A", "B", "*")]
    assert (await call(body=asking())).status_code == 200
    await metering.finish()
    await spend.close()
    part = part_of("HONG")
    spent = {model: int(await redis.get(name(part, f"spent:{MONTH}:user:HONG:{model}")) or 0) for model in "AB*"}
    assert spent == {"A": 0, "B": ON_B, "*": ON_B}
    assert await held(redis) == {}
    requests = await fields(redis, "*}limit:*", "r")
    tokens = await fields(redis, "*}limit:*", "t")
    assert sorted((requests[k], tokens[k]) for k in requests) == [(1, 0), (1, 18), (2, 18)]


@pytest.mark.parametrize("kind", ["limit", "budget"])
async def test_the_next_model_may_refuse(small, redis, kind):
    if kind == "limit":
        small.backend.rules = [rule("user", 1, model="B")]
    else:
        small.backend.budgets = [budget("user", DOLLAR, "B")]
    assert (await call(body=asking())).status_code == 200
    refused = await call(body=asking())
    assert refused.status_code == 429
    assert "model B" in refused.json()["error"]["message"]
    assert refused.headers["x-gateway-model"] == "B"
    assert models_sent(small) == ["A", "B", "A"]


async def test_a_client_that_leaves_the_second_model_leaves_nothing_held(small, redis):
    small.backend.budgets = [budget("user", 1000 * DOLLAR, model) for model in ("A", "B")]
    stream, answer = streaming(HELLO, 0.05, HELLO, DONE, 0.05, LAST)
    refuse = small.answer
    small.answer = lambda request: refuse(request) if json.loads(request.content)["model"] == "A" else answer(request)
    await leave((b'"hi"', 1), asking(stream=True))
    await metering.finish()
    await spend.close()
    assert models_sent(small) == ["A", "B"]
    assert await held(redis) == {}
    assert stream.closed


async def test_a_key_in_two_headers_is_read_the_same_way_each_time(small, redis):
    small.backend.rules = [rule("user", 5)]
    headers = {"Authorization": "Bearer sk-hong", "x-api-key": "sk-other"}
    assert (await call(body=asking(), headers=headers)).status_code == 200
    assert [r.headers["authorization"] for r in small.sent] == ["Bearer sk-hong"] * 2
    assert not any("x-api-key" in r.headers for r in small.sent)


async def test_the_usage_of_a_stream_stays_out_of_an_answer_that_did_not_ask_for_it(small, redis):
    """The gateway asks for it at each model."""
    small.backend.rules = [rule("user", 5, 10_000, "B")]
    _, answer = streaming(HELLO, DONE, LAST, "[DONE]")
    refuse = small.answer
    small.answer = lambda request: refuse(request) if json.loads(request.content)["model"] == "A" else answer(request)
    said = await call(body=asking(stream=True))
    assert "usage" not in said.text and "[DONE]" in said.text
    assert json.loads(small.sent[1].content)["stream_options"] == {"include_usage": True}

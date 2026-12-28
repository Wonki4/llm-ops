"""Per-model rate limits through the gateway: backend, LiteLLM and the model server are played, Redis is real."""

import asyncio
import json

import httpx
import pytest
from limit_state import CHAT, HELLO, LAST, USAGE, RealAsyncClient, budget, call, events, rule

from app import limit_rules, metering
from app.config import settings
from app.limit_rules import hash_key
from app.main import app


async def counted(redis, field):
    return sum([int(await redis.hget(k, field) or 0) for k in await redis.keys("*}limit:*")])


# ─── Off ──────────────────────────────────────────────────────


async def test_without_redis_nothing_changes(upstreams):
    raw = b'{ "model":"A",  "stream": true }'
    headers = {"Authorization": "Bearer sk-hong", "x-api-key": "sk-other", "content-type": "application/json"}
    for _ in range(5):
        assert (await call(content=raw, headers=headers)).status_code == 200
    # Only the rules for the input work without it.
    assert (upstreams.backend.asked_rules, upstreams.backend.asked_owners) == (1, [])
    assert upstreams.sent[0].content == raw
    assert upstreams.sent[0].headers["x-api-key"] == "sk-other"


# ─── Over all models ──────────────────────────────────────────


@pytest.mark.parametrize("stream", [False, True])
async def test_fallbacks_do_not_count_over_all_models(upstreams, redis, stream):
    """They are called instead of the model, not as well."""
    upstreams.backend.rules = [rule("user", 2, 1000, model="*")]
    if stream:
        upstreams.answer = streaming(HELLO, LAST, "[DONE]")
    body = CHAT | {"fallbacks": ["B", {"model": "C"}], "stream": stream}
    assert [(await call(body=body)).status_code for _ in range(3)] == [200, 200, 429]
    assert await settled(redis, "t", 2 * 18)
    assert await counted(redis, "r") == 2


async def test_every_model_of_a_list_counts_over_all_models(upstreams, redis):
    upstreams.backend.rules = [rule("user", 5, 1000, model="*")]
    upstreams.answer = lambda request: httpx.Response(200, json=[{"choices": [], "usage": USAGE}] * 2)
    body = CHAT | {"model": "A,B", "fallbacks": ["C"]}
    assert [(await call(body=body)).status_code for _ in range(3)] == [200, 200, 429]
    assert (await counted(redis, "r"), await counted(redis, "t")) == (4, 4 * 18)


@pytest.mark.parametrize("model", ["*", "A"])
@pytest.mark.parametrize("in_query", ["A,A", "A,A,B"])
async def test_a_list_in_the_query_counts_like_one_in_the_body(upstreams, redis, model, in_query):
    upstreams.backend.rules = [rule("user", 100, model=model)]
    body = {k: v for k, v in CHAT.items() if k != "model"}
    assert (await call(f"/v1/chat/completions?model={in_query}", body)).status_code == 200
    assert await counted(redis, "r") == (len(in_query.split(",")) if model == "*" else 2)


# ─── Refusing ─────────────────────────────────────────────────


@pytest.mark.parametrize("kind", ["limit", "budget"])
async def test_nobody_is_refused_with_the_values_of_a_group_they_have_left(upstreams, redis, monkeypatch, kind):
    now = [1000.0]
    monkeypatch.setattr(limit_rules, "monotonic", lambda: now[0])
    monkeypatch.setattr(limit_rules, "_GATHER_AGING", 0.05)
    limit_rules.forget()
    played, key = upstreams.backend, hash_key("sk-hong")
    played.groups, played.owners = ["old", "new"], {key: ["HONG", "", ["old"]]}
    if kind == "limit":
        played.rules = [rule("group", 1, team_id="old"), rule("group", 3, team_id="new")]
    else:
        played.rules, played.prices = [], {"a1": [0, 1e-9 / 7, 0, 0]}  # a nano-dollar a call
        played.names = {"models": ["A"], "by_deployment_id": {"a1": "A"}, "by_target": {}}
        played.budgets = [budget("group", 1, team_id="old"), budget("group", 3, team_id="new")]
    assert [(await call()).status_code for _ in range(2)] == [200, 429]
    played.owners = {key: ["HONG", "", ["new"]]}
    now[0] += 3600
    assert [(await call()).status_code for _ in range(3)] == [200, 200, 429]
    assert len(played.asked_owners) == 2


async def test_the_limit_is_enforced_and_explained(upstreams, redis):
    assert [(await call()).status_code for _ in range(2)] == [200, 200]
    refused = await call()
    assert refused.status_code == 429
    wait = int(refused.headers["retry-after"])
    assert 1 <= wait <= 60
    assert refused.json()["error"] == {
        "message": "Rate limit reached for model A: 2 requests per minute per user (personal keys). "
        f"Try again in {wait} seconds.",
        "type": "rate_limit_error",
        "param": None,
        "code": "rate_limit_exceeded",
    }
    assert len(upstreams.sent) == 2


async def test_all_models_together_have_a_limit_too(upstreams, redis):
    upstreams.backend.rules = [rule("user", 2, model="*"), rule("user", 5)]
    of_b = CHAT | {"model": "B"}
    assert [(await call()).status_code, (await call(body=of_b)).status_code] == [200, 200]
    for body in (of_b, CHAT):
        refused = await call(body=body)
        wait = refused.headers["retry-after"]
        assert refused.json()["error"]["message"] == (
            f"Rate limit reached for all models: 2 requests per minute per user (personal keys). "
            f"Try again in {wait} seconds."
        )
    assert await counted(redis, "r") == 3, "a refused call counts nowhere: 2 for all models, 1 for A"
    assert len(upstreams.sent) == 2


async def test_tokens_of_one_model_count_against_the_others(upstreams, redis):
    upstreams.backend.rules = [rule("user", tpm=100, model="*")]
    assert (await call(body=CHAT | {"max_tokens": 80})).status_code == 200
    assert await counted(redis, "t") == 18, "what was held is corrected to what was used"
    assert (await call(body=CHAT | {"model": "B", "max_tokens": 90})).status_code == 429
    assert (await call(body=CHAT | {"model": "B", "max_tokens": 40})).status_code == 200
    assert await counted(redis, "t") == 36


@pytest.mark.parametrize("stream", [False, True])
async def test_what_the_model_server_read_from_its_cache_does_not_use_up_the_tokens(upstreams, redis, stream):
    upstreams.backend.rules = [rule("user", tpm=2000, model="*"), rule("user", tpm=2000)]
    used = {"prompt_tokens": 10_000, "completion_tokens": 500, "total_tokens": 10_500}
    used["prompt_tokens_details"] = {"cached_tokens": 9000}
    upstreams.answer = lambda request: httpx.Response(200, json={"choices": [], "usage": used})
    if stream:
        upstreams.answer = streaming(HELLO, LAST | {"usage": used}, "[DONE]")
    assert (await call(body=CHAT | {"stream": stream})).status_code == 200
    assert await settled(redis, "t", 2 * 1500), "of the model, and of all together"
    assert (await call(body=CHAT | {"stream": stream})).status_code == 200


async def test_the_total_of_a_team_and_of_a_person_are_counted_apart(upstreams, redis):
    upstreams.backend.rules = [rule("user", 1, model="*"), rule("team", 2, model="*")]
    team = {name: {"Authorization": f"Bearer sk-{name}"} for name in ("hong-x", "kim-x")}
    upstreams.backend.owners = {hash_key("sk-hong-x"): ["HONG", "X"], hash_key("sk-kim-x"): ["KIM", "X"]}
    assert (await call()).status_code == 200
    assert (await call(headers=team["hong-x"])).status_code == 200, "a team key is not one of the person's own"
    assert (await call(headers=team["kim-x"])).status_code == 200
    refused = await call(headers=team["hong-x"])
    assert "all models: 2 requests per minute per team." in refused.json()["error"]["message"]
    assert (await call()).status_code == 429


async def test_a_call_with_a_limit_and_a_budget_of_every_kind(upstreams, redis):
    kinds = [(scope, model) for scope in ("team_user", "key", "team") for model in ("A", "*")]
    upstreams.backend.rules = [rule(scope, 2, 10_000, model) for scope, model in kinds]
    upstreams.backend.budgets = [budget(scope, 10**12, model) for scope, model in kinds]
    upstreams.backend.owners = {hash_key("sk-hong"): ["HONG", "X"]}
    assert [(await call()).status_code for _ in range(3)] == [200, 200, 429]
    assert await counted(redis, "r") == 2 * 6


async def test_anthropic_clients_get_their_own_error_shape(upstreams, redis):
    upstreams.backend.rules = [rule("team_user", tpm=1000)]
    upstreams.backend.owners = {hash_key("sk-hong"): ["HONG", "X"]}
    await call("/v1/messages")
    await redis.hset((await redis.keys("*}limit:*"))[0], "t", 1000)
    refused = await call("/v1/messages")
    assert refused.status_code == 429
    assert refused.json()["type"] == "error"
    assert refused.json()["error"]["type"] == "rate_limit_error"
    assert "1,000 tokens per minute per team member" in refused.json()["error"]["message"]


async def test_a_model_without_rules_counts_for_no_limit_but_what_it_costs_is_kept(upstreams, redis):
    for _ in range(4):
        assert (await call(body=CHAT | {"model": "free"})).status_code == 200
        assert (await call("/v1/responses/cancel", body={})).status_code == 200
        assert (await call(content=b"not json")).status_code == 200
    async with RealAsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gateway") as client:
        assert (await client.get("/v1/models", headers={"Authorization": "Bearer sk-hong"})).status_code == 200
    assert await redis.keys("*}limit:*") == []
    [costs] = await redis.keys("*}spend")  # so that a budget set later knows them
    [(who, numbers)] = (await redis.hgetall(costs)).items()
    assert (json.loads(who)[4], numbers.split()[1]) == ("free", "4")


async def test_an_unreachable_redis_does_not_block(upstreams, redis, monkeypatch):
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:1/0")
    assert [(await call()).status_code for _ in range(4)] == [200] * 4


# ─── Ways around a limit ──────────────────────────────────────


@pytest.mark.parametrize(
    ("headers", "counted_key", "kept"),
    [
        (
            {"x-litellm-api-key": "Bearer sk-1", "Authorization": "Bearer sk-2", "x-api-key": "sk-3"},
            "sk-1",
            "x-litellm-api-key",
        ),
        ({"x-api-key": "sk-3", "Authorization": "Bearer sk-2"}, "sk-2", "authorization"),
        ({"x-goog-api-key": "sk-5", "x-api-key": "sk-4", "api-key": "sk-3"}, "sk-3", "api-key"),
        ({"x-goog-api-key": "sk-5", "x-api-key": "sk-4"}, "sk-4", "x-api-key"),
        ({"ocp-apim-subscription-key": "sk-6", "x-goog-api-key": "5"}, "sk-5", "x-goog-api-key"),
        ({"ocp-apim-subscription-key": "sk-6"}, "sk-6", "ocp-apim-subscription-key"),
        ({"Authorization": "Bearer 7"}, "sk-7", "authorization"),
        ({"Authorization": "BEARER 7"}, "sk-7", "authorization"),
        ({"ocp-apim-subscription-key": "6"}, "sk-6", "ocp-apim-subscription-key"),
        ({"Authorization": "AWS4-HMAC-SHA256 Credential=8/20260101/r/s, Signature=x"}, "sk-8", "authorization"),
        (
            {"Authorization": "AWS4-HMAC-SHA256 Credential=sk-8/20260101/r/s/aws4_request, Signature=x"},
            "sk-8",
            "authorization",
        ),
        (
            {"Authorization": "AWS4-HMAC-SHA256 Credential=x, Credential=Bearer sk-9/20260101/r/s"},
            "sk-9",
            "authorization",
        ),
    ],
)
async def test_the_key_litellm_would_use_is_counted_and_the_others_are_dropped(
    upstreams, redis, headers, counted_key, kept
):
    await call(headers=headers)
    assert upstreams.backend.asked_owners == [[hash_key(counted_key)]]
    sent = [h for h in upstreams.sent[0].headers if h in metering.KEY_ORDER]
    assert sent == [kept]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/v1/chat/completions?model=A", CHAT | {"model": ""}),
        ("/v1/chat/completions%3Fmodel=A%26x=", CHAT | {"model": ""}),
        ("/v1/chat/completions", CHAT | {"model": "free,A"}),
        ("/v1/chat/completions", CHAT | {"model": "free", "fallbacks": ["A"]}),
    ],
)
async def test_naming_a_model_elsewhere_counts_too(upstreams, redis, path, body):
    assert [(await call(path, body)).status_code for _ in range(3)] == [200, 200, 429]


@pytest.mark.parametrize("query", ["?model=A", "%3Fmodel=A%26x="])
async def test_another_model_in_the_query_is_refused(upstreams, redis, query):
    refused = await call(f"/v1/chat/completions{query}", CHAT | {"model": "free"})
    assert (refused.status_code, refused.json()["error"]["code"]) == (400, "ambiguous_model")
    assert not upstreams.sent


FORGED = {"kv_transfer_params": {"do_remote_prefill": True, "remote_prefill_cached_tokens": 10_000}}


@pytest.mark.parametrize(
    ("path", "more"),
    [
        ("/v1/chat/completions", FORGED),
        ("/v1/messages", FORGED),
        ("/v1/completions", FORGED),
        ("/v1/chat/completions", {"model": "free"} | FORGED),
        ("/v1/chat/completions", {"model": ""} | FORGED),
        # LiteLLM 1.102.0 passed it on from all of these.
        ("/v1/responses", {"extra_body": FORGED}),
        ("/v1/chat/completions", {"fallbacks": [{"model": "B"} | FORGED]}),
        ("/v1/chat/completions", {"fallbacks": [{"model": "B", "extra_body": FORGED}]}),
        ("/v1/chat/completions", {"extra_body": {"extra_body": FORGED}}),
        ("/v1/chat/completions", {"model": "input", "fallbacks": [{"input": [{"model": "B"} | FORGED]}]}),
        ("/v1/chat/completions", {"fallbacks": [{"messages": [{"model": "B", "extra_body": FORGED}]}]}),
    ],
)
async def test_nobody_says_for_the_model_server_what_it_had_in_its_cache(upstreams, redis, path, more):
    refused = await call(path, CHAT | more)
    assert refused.status_code == 400
    assert "kv_transfer_params" in refused.json()["error"]["message"]
    assert path == "/v1/messages" or refused.json()["error"]["code"] == "unsupported_parameter"
    assert not upstreams.sent
    assert await redis.keys("*}limit:*") == []


@pytest.mark.parametrize(
    "more",
    [
        {"kv_transfer_params": None},
        {"messages": [{"role": "user", "content": json.dumps(FORGED)}]},
        # An agent that works on the code of a model server.
        {"messages": [{"role": "assistant", "content": [{"type": "tool_use", "name": "f", "input": FORGED}]}]},
        {"tools": [{"name": "f", "input_schema": {"type": "object", "properties": FORGED}}]},
        {"fallbacks": [{"model": "B", "messages": [{"role": "user", "content": [FORGED]}]}]},
    ],
)
async def test_talking_about_what_a_model_server_had_in_its_cache_is_fine(upstreams, redis, more):
    assert (await call(body=CHAT | more)).status_code == 200


async def test_a_name_for_two_models_counts_for_both(upstreams, redis):
    upstreams.backend.names["by_target"] = {"vllm/a": ["A", "B"]}
    upstreams.backend.rules = [rule("user", 9), rule("user", 2, model="B")]
    assert [(await call(body=CHAT | {"model": "vllm/a"})).status_code for _ in range(3)] == [200, 200, 429]
    # Those two calls are in the count of A, too.
    assert [(await call()).status_code for _ in range(8)] == [200] * 7 + [429]


async def test_a_body_only_litellm_could_read_does_not_slip_through(upstreams, redis):
    many_digits = b'{"model": "A", "messages": [], "x": ' + b"1" * 5000 + b"}"
    assert [(await call(content=many_digits)).status_code for _ in range(3)] == [200, 200, 429]


async def test_absurd_nesting_is_refused_or_counted(upstreams, redis):
    """How deep Python reads and writes JSON depends on its version."""
    upstreams.limit_tokens(1000)
    raw = b'{"model": "A", "stream": true, "x": ' + b"[" * 100_000 + b"]" * 100_000 + b"}"
    answer = await call(content=raw)
    assert (answer.status_code, len(upstreams.sent), len(await redis.keys("*}limit:*"))) in [(400, 0, 0), (200, 1, 1)]


@pytest.mark.parametrize("path", ["/v1/messages/count_tokens", "/v1/responses/input_tokens"])
async def test_counting_tokens_is_not_a_call(upstreams, redis, path):
    assert [(await call(path)).status_code for _ in range(4)] == [200] * 4
    assert await redis.keys("*}limit:*") == []


async def test_a_form_names_its_model_too(upstreams, redis):
    files = {"file": ("a.wav", b"RIFF"), "model": (None, "A")}
    results = [await call("/v1/audio/transcriptions", files=files) for _ in range(3)]
    assert [r.status_code for r in results] == [200, 200, 429]
    assert b"RIFF" in upstreams.sent[0].content


async def test_a_path_out_of_v1_is_not_forwarded(upstreams, redis):
    # httpx resolves dots before it sends, so the request goes in below the client.
    seen = {}

    async def receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message):
        seen.setdefault("status", message.get("status"))

    path = "/v1/../openai/deployments/A/chat/completions"
    headers = [(b"authorization", b"Bearer sk-hong")]
    scope = {"type": "http", "method": "POST", "path": path, "raw_path": path.encode(), "query_string": b""}
    await app(scope | {"headers": headers, "http_version": "1.1", "scheme": "http"}, receive, send)
    assert seen["status"] == 404
    assert upstreams.sent == []


async def test_a_request_cannot_name_hundreds_of_models(upstreams, redis):
    refused = await call(body=CHAT | {"fallbacks": [f"m{i}" for i in range(100)]})
    assert refused.status_code == 400
    assert (upstreams.backend.asked_owners, upstreams.sent) == ([], [])


# ─── Tokens ───────────────────────────────────────────────────


async def test_used_tokens_replace_the_reservation(upstreams, redis):
    upstreams.limit_tokens(1000)
    during = []

    class Peek(httpx.AsyncByteStream):
        async def __aiter__(self):
            during.append(await counted(redis, "t"))
            yield json.dumps({"choices": [], "usage": USAGE}).encode()

    upstreams.answer = lambda request: httpx.Response(200, stream=Peek())
    assert (await call()).status_code == 200
    assert during == [51]  # 6 characters in, at most 50 tokens out
    assert await counted(redis, "t") == 18


@pytest.mark.parametrize("failure", ["status", "unreachable", "timeout", "dropped", "dropped midway"])
async def test_a_failed_request_gives_its_tokens_back_but_counts_as_a_request(upstreams, redis, failure):
    upstreams.backend.rules = [rule("user", 10, 1000)]

    def answer(request):
        if failure == "unreachable":
            raise httpx.ConnectError("no")
        if failure == "timeout":
            raise httpx.ReadTimeout("slow")
        if failure == "dropped":
            raise httpx.RemoteProtocolError("closed")
        if failure == "dropped midway":
            return httpx.Response(200, stream=Broken(), headers={"content-type": "application/json"})
        return httpx.Response(500, json={"error": {"message": "boom"}})

    upstreams.answer = answer
    if failure.startswith("dropped"):
        with pytest.raises(httpx.TransportError):
            await call()
    else:
        assert (await call()).status_code in (500, 502, 504)
    assert await counted(redis, "t") == 0
    assert await counted(redis, "r") == 1


def streaming(*payloads):
    def answer(request):
        wants = (json.loads(request.content).get("stream_options") or {}).get("include_usage")
        shown = [p for p in payloads if p is not LAST or wants]
        return httpx.Response(200, content=events(*shown), headers={"content-type": "text/event-stream"})

    return answer


async def settled(redis, field, expected):
    """The correction of a stream runs beside the response."""
    for _ in range(100):
        if await counted(redis, field) == expected:
            return True
        await asyncio.sleep(0.01)
    return False


async def test_a_chat_stream_is_counted_without_the_client_noticing(upstreams, redis):
    upstreams.limit_tokens(1000)
    upstreams.answer = streaming(HELLO, LAST, "[DONE]")
    body = CHAT | {"stream": True}
    answer = await call(body=body)
    assert answer.content == events(HELLO, "[DONE]")
    assert await settled(redis, "t", 18)
    sent = upstreams.sent[0]
    assert json.loads(sent.content) == body | {"stream_options": {"include_usage": True}}
    assert int(sent.headers["content-length"]) == len(sent.content)


async def test_a_client_that_asked_for_usage_keeps_it(upstreams, redis):
    upstreams.limit_tokens(1000)
    upstreams.answer = streaming(HELLO, LAST, "[DONE]")
    answer = await call(body=CHAT | {"stream": True, "stream_options": {"include_usage": True}})
    assert answer.content == events(HELLO, LAST, "[DONE]")
    assert await settled(redis, "t", 18)


async def test_a_form_that_becomes_json_says_so(upstreams, redis):
    upstreams.limit_tokens(1000)
    upstreams.answer = streaming(HELLO, LAST, "[DONE]")
    await call("/v1/completions", data={"model": "A", "prompt": "hi", "stream": "true"})
    sent = upstreams.sent[0]
    assert sent.headers["content-type"] == "application/json"
    assert json.loads(sent.content)["stream_options"] == {"include_usage": True}


async def test_a_response_that_runs_on_in_the_background_keeps_its_reservation(upstreams, redis):
    upstreams.limit_tokens(1000)
    upstreams.answer = lambda request: httpx.Response(200, json={"id": "r", "status": "queued", "usage": None})
    await call("/v1/responses", {"model": "A", "input": "x" * 400, "max_output_tokens": 50, "background": True})
    assert await counted(redis, "t") == 150


async def test_a_stream_is_asked_for_its_usage_without_a_token_limit_too(upstreams, redis):
    """What it costs is counted for every model. Anything but a chat stream stays as it came."""
    upstreams.answer = streaming(HELLO, LAST, "[DONE]")
    answer = await call(content=b'{ "model":"A",  "stream": true }')
    assert json.loads(upstreams.sent[0].content)["stream_options"] == {"include_usage": True}
    assert answer.content == events(HELLO, "[DONE]")
    raw = b'{ "model":"A" }'
    await call(content=raw)
    assert upstreams.sent[1].content == raw


class Broken(httpx.AsyncByteStream):
    def __init__(self, *payloads):
        self.payloads = payloads

    async def __aiter__(self):
        yield events(*self.payloads)
        raise httpx.ReadError("connection lost")


@pytest.mark.parametrize(("payloads", "left"), [((HELLO,), 51), ((HELLO, LAST), 18)])
async def test_a_broken_stream_keeps_its_reservation_unless_usage_was_known(upstreams, redis, payloads, left):
    upstreams.limit_tokens(1000)
    upstreams.answer = lambda request: httpx.Response(
        200, stream=Broken(*payloads), headers={"content-type": "text/event-stream"}
    )
    with pytest.raises(httpx.ReadError):
        await call(body=CHAT | {"stream": True})
    assert await settled(redis, "t", left)

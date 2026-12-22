"""Per-model rate limits through the gateway: backend, LiteLLM and the model server are played, Redis is real."""

import asyncio
import json
import os

import httpx
import pytest
from limit_state import forget
from redis.asyncio import Redis

import app.proxy as proxy
from app import metering, rate_limit
from app.config import settings
from app.main import app

_RealAsyncClient = httpx.AsyncClient
USAGE = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
CHAT = {"model": "A", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 50}


class Upstreams:
    """Plays the backend, which knows the rules, and LiteLLM."""

    def __init__(self):
        self.rules = {"A": [{"scope": "user", "subject": "HONG", "rpm": 2, "tpm": None}]}
        self.asked: list[dict] = []
        self.sent: list[httpx.Request] = []
        self.answer = lambda request: httpx.Response(200, json={"choices": [], "usage": USAGE})

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/external/rate-limits":
            asked = json.loads(request.content)
            self.asked.append(asked)
            limits = [{"model": asked["model"]} | rule for rule in self.rules.get(asked["model"], [])]
            return httpx.Response(200, json={"limits": limits})
        self.sent.append(request)
        return self.answer(request)

    def limit_tokens(self, tpm):
        self.rules = {"A": [{"scope": "user", "subject": "HONG", "rpm": None, "tpm": tpm}]}


@pytest.fixture
def upstreams(monkeypatch):
    up = Upstreams()

    def factory(*args, **kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(up.handler))
        return _RealAsyncClient(*args, **kwargs)

    monkeypatch.setattr(proxy.httpx, "AsyncClient", factory)
    monkeypatch.setattr(proxy, "_LITELLM_BASE", "http://litellm:4000")
    monkeypatch.setattr(settings, "backend_base_url", "http://backend:8000")
    monkeypatch.setattr(settings, "backend_api_key", "shared")
    monkeypatch.setattr(settings, "redis_url", "")
    forget()
    yield up
    forget()


@pytest.fixture
async def redis(upstreams, monkeypatch):
    url = os.environ.get("RATE_LIMIT_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set RATE_LIMIT_TEST_REDIS_URL to a throwaway Redis to exercise the limits")
    monkeypatch.setattr(settings, "redis_url", url)
    client = Redis.from_url(url, decode_responses=True)
    await client.flushdb()
    seconds, _ = await client.time()
    if seconds % 60 > 55:
        await asyncio.sleep(60 - seconds % 60)
    yield client
    await client.aclose()


async def counted(redis, field):
    return sum([int(await redis.hget(k, field) or 0) for k in await redis.keys("*")])


async def call(path="/v1/chat/completions", body=CHAT, headers=None, **more):
    async with _RealAsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gateway") as client:
        more = more or {"json": body}
        return await client.post(path, headers=headers or {"Authorization": "Bearer sk-hong"}, **more)


# ─── Off ──────────────────────────────────────────────────────


async def test_without_redis_nothing_changes(upstreams):
    raw = b'{ "model":"A",  "stream": true }'
    headers = {"Authorization": "Bearer sk-hong", "x-api-key": "sk-other", "content-type": "application/json"}
    for _ in range(5):
        assert (await call(content=raw, headers=headers)).status_code == 200
    assert upstreams.asked == []
    assert upstreams.sent[0].content == raw
    assert upstreams.sent[0].headers["x-api-key"] == "sk-other"


# ─── Refusing ─────────────────────────────────────────────────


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


async def test_anthropic_clients_get_their_own_error_shape(upstreams, redis):
    upstreams.rules = {"A": [{"scope": "team_user", "subject": "X:HONG", "rpm": None, "tpm": 1000}]}
    await call("/v1/messages")
    await redis.hset((await redis.keys("*"))[0], "t", 1000)
    refused = await call("/v1/messages")
    assert refused.status_code == 429
    assert refused.json()["type"] == "error"
    assert refused.json()["error"]["type"] == "rate_limit_error"
    assert "1,000 tokens per minute per team member" in refused.json()["error"]["message"]


async def test_models_without_rules_and_other_requests_are_not_counted(upstreams, redis):
    for _ in range(4):
        assert (await call(body=CHAT | {"model": "free"})).status_code == 200
        assert (await call("/v1/responses/cancel", body={})).status_code == 200
        assert (await call(content=b"not json")).status_code == 200
    async with _RealAsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gateway") as client:
        assert (await client.get("/v1/models", headers={"Authorization": "Bearer sk-hong"})).status_code == 200
    assert await redis.keys("*") == []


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
    assert upstreams.asked == [{"key_hash": rate_limit.hash_key(counted_key), "model": "A"}]
    sent = [h for h in upstreams.sent[0].headers if h in metering.KEY_ORDER]
    assert sent == [kept]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/v1/chat/completions?model=A", CHAT | {"model": "free"}),
        ("/v1/chat/completions%3Fmodel=A%26x=", CHAT | {"model": "free"}),
        ("/v1/chat/completions", CHAT | {"model": "free,A"}),
        ("/v1/chat/completions", CHAT | {"model": "free", "fallbacks": ["A"]}),
    ],
)
async def test_naming_a_model_elsewhere_counts_too(upstreams, redis, path, body):
    assert [(await call(path, body)).status_code for _ in range(3)] == [200, 200, 429]


async def test_a_name_for_two_models_counts_for_both(upstreams, redis):
    rule = {"scope": "user", "subject": "HONG", "tpm": None}
    upstreams.rules = {
        "A": [rule | {"rpm": 9}],
        "vllm/a": [rule | {"model": "A", "rpm": 9}, rule | {"model": "B", "rpm": 2}],
    }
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
    assert (answer.status_code, len(upstreams.sent), len(await redis.keys("*"))) in [(400, 0, 0), (200, 1, 1)]


@pytest.mark.parametrize("path", ["/v1/messages/count_tokens", "/v1/responses/input_tokens"])
async def test_counting_tokens_is_not_a_call(upstreams, redis, path):
    assert [(await call(path)).status_code for _ in range(4)] == [200] * 4
    assert await redis.keys("*") == []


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
    assert upstreams.asked == upstreams.sent == []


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
    upstreams.rules = {"A": [{"scope": "user", "subject": "HONG", "rpm": 10, "tpm": 1000}]}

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


def events(*payloads):
    return "".join(f"data: {p if isinstance(p, str) else json.dumps(p)}\n\n" for p in payloads).encode()


HELLO = {"choices": [{"index": 0, "delta": {"content": "hi"}}]}
LAST = {"choices": [{"index": 0, "delta": {}}], "usage": USAGE}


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


async def test_a_request_limit_alone_leaves_the_body_as_it_came(upstreams, redis):
    upstreams.answer = streaming(HELLO, "[DONE]")
    raw = b'{ "model":"A",  "stream": true }'
    await call(content=raw)
    assert upstreams.sent[0].content == raw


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

"""Money held for calls in progress, through the gateway: backend, LiteLLM and the model server are played."""

import asyncio
import json
import time

import httpx
import pytest
from limit_state import CHAT, DONE, FOREVER, HELLO, LAST, MONTH, USAGE, budget, call, events, leave, rule, streaming

from app import holds, limit_rules, metering, rate_limit, shards, spend
from app.limit_rules import hash_key
from app.main import app
from app.shards import name, part_of

DOLLAR = 10**9
KEY = hash_key("sk-hong")
STREAM = CHAT | {"stream": True}
PRICES = {"a1": [0.01, 0.1, 0.001, 0.02], "b1": [0.02, 0.2, 0.002, 0.04], "f1": [0.0, 0.0, 0.0, 0.0]}
ON_A = 810_000_000  # what USAGE costs there
SPENT = name(part_of("HONG"), f"spent:{MONTH}:user:HONG:A")
SSE = {"content-type": "text/event-stream", "x-litellm-model-id": "a1"}


@pytest.fixture(autouse=True)
def sold(upstreams):
    """Models with prices, and a budget for A and for all of them."""
    backend = upstreams.backend
    backend.rules, backend.prices = [], PRICES
    backend.names = {"models": ["A", "B", "F"], "by_deployment_id": {"a1": "A", "b1": "B", "f1": "F"}, "by_target": {}}
    backend.budgets = [budget("user", 1000 * DOLLAR), budget("user", 1000 * DOLLAR, "*")]
    upstreams.answer = answered()
    return upstreams


@pytest.fixture
def reserved(monkeypatch):
    """What each call that passed was let through with."""
    found, really = [], rate_limit.acquire

    async def acquire(*args, **more):
        answer = await really(*args, **more)
        found.append(answer)
        return answer

    monkeypatch.setattr(rate_limit, "acquire", acquire)
    return found


def answered(deployment="a1", payload=None, status=200, **headers):
    payload = {"choices": [], "usage": USAGE} if payload is None else payload
    return lambda request: httpx.Response(status, headers={"x-litellm-model-id": deployment} | headers, json=payload)


class Waiting(httpx.AsyncByteStream):
    """An answer that takes as long as the test wants."""

    def __init__(self, usage=USAGE):
        self.may_end, self.calls, self.usage = asyncio.Event(), 0, usage

    async def __aiter__(self):
        self.calls += 1
        async with asyncio.timeout(5):
            await self.may_end.wait()
        yield json.dumps({"choices": [], "usage": self.usage}).encode()

    def answer(self, request):
        return httpx.Response(200, headers={"x-litellm-model-id": "a1"}, stream=self)

    async def for_calls(self, number):
        async with asyncio.timeout(3):
            while self.calls < number:
                await asyncio.sleep(0.01)


async def held(redis) -> dict[str, int]:
    found = {}
    for key in await redis.keys("*}held:*"):
        found |= {field: int(n) for field, n in (await redis.hgetall(key)).items()}
    return found


async def usual(redis, whose=KEY, model="A"):
    today, _ = holds.usual_keys(time.time())
    return await redis.hget(name(part_of("HONG"), today), f"{whose}:{model}")


async def is_known(redis, numbers="1000 1000 7", model="A"):
    """The key has had answers like USAGE."""
    today, _ = holds.usual_keys(time.time())
    await redis.hset(name(part_of("HONG"), today), f"{KEY}:{model}", numbers)


# ─── Refusing ─────────────────────────────────────────────────


@pytest.mark.parametrize("stream", [False, True])
async def test_a_hundred_calls_at_once_stay_within_the_budget(upstreams, redis, stream):
    upstreams.backend.budgets = [budget("user", 10 * DOLLAR)]
    await is_known(redis, "11000 11000 7")

    async def slowly():
        await asyncio.sleep(0.3)
        yield events(HELLO, DONE, LAST) if stream else json.dumps({"choices": [], "usage": USAGE}).encode()

    class Slow(httpx.AsyncByteStream):
        def __aiter__(self):
            return slowly()

    headers = SSE if stream else {"x-litellm-model-id": "a1"}
    upstreams.answer = lambda request: httpx.Response(200, headers=headers, stream=Slow())
    body = CHAT | {"messages": [{"role": "user", "content": "x" * 40}], "stream": stream, "max_tokens": 7}  # 11 tokens
    answers = await asyncio.gather(*(call(body=body) for _ in range(100)))
    await metering.finish()
    await spend.close()
    codes = [a.json()["error"]["code"] for a in answers if a.status_code != 200]
    assert set(codes) == {"budget_in_use"}
    assert 100 - len(codes) == 13, "0.81 dollars each: only the last one goes over 10"
    assert int(await redis.get(SPENT)) == 13 * ON_A
    assert await held(redis) == {}


@pytest.mark.parametrize(
    "asked",
    [
        {"model": "F", "fallbacks": ["B"]},
        {"model": "F", "fallbacks": [{"model": "B", "messages": [{"role": "user", "content": "x" * 40}]}]},
        {"model": "F,F", "context_window_fallbacks": [{"F": ["B"]}]},
    ],
)
async def test_a_free_model_is_no_way_around_a_budget(upstreams, redis, asked):
    """LiteLLM calls B when F fails, and whoever asks can see to that."""
    upstreams.backend.budgets = [budget("user", 10 * DOLLAR, "*")]
    answer = Waiting()
    upstreams.answer = lambda request: httpx.Response(200, headers={"x-litellm-model-id": "b1"}, stream=answer)
    calls = [asyncio.create_task(call(body=CHAT | {"max_tokens": 7} | asked)) for _ in range(40)]
    await asyncio.sleep(0.5)
    answer.may_end.set()
    codes = [r.status_code for r in await asyncio.gather(*calls)]
    each = 1.42 if "content" not in str(asked) else 1.62
    each *= asked["model"].count("F")
    assert codes.count(200) <= 10 / each + 1
    assert set(codes) == {200, 429}


async def test_a_second_try_with_more_input_is_no_way_around_a_budget(upstreams, redis, reserved):
    again = {"model": "A", "messages": [{"role": "user", "content": "x" * 39_996}]}
    await call(body=CHAT | {"max_tokens": 7, "fallbacks": [again]})
    assert reserved[-1].held.amounts["user:HONG:*"] == (10_000 * 0.01 + 1000 * 0.1) * DOLLAR


@pytest.mark.parametrize("size", [(4, 39_996), (39_996, 4)], ids=["large", "small"])
async def test_an_input_only_a_fallback_has_does_not_make_the_next_one_cheap(upstreams, redis, reserved, size):
    said, instead = ([{"role": "user", "content": "x" * n}] for n in size)
    for _ in range(15):
        body = CHAT | {"messages": said, "fallbacks": [{"model": "A", "messages": instead}]}
        assert (await call(body=body)).status_code == 200
    await call(body=CHAT | {"messages": [{"role": "user", "content": "x" * 399_996}]})
    assert reserved[-1].held.amounts["user:HONG:*"] >= 100_000 * 0.01 * DOLLAR


async def test_tiny_answers_are_no_way_around_a_budget(upstreams, redis):
    upstreams.backend.budgets = [budget("user", 1000 * DOLLAR)]
    upstreams.answer = answered(payload={"choices": [], "usage": USAGE | {"completion_tokens": 1}})
    for _ in range(15):
        assert (await call(body=CHAT | {"max_tokens": 1000})).status_code == 200
    answer = Waiting(USAGE | {"completion_tokens": 1000})
    upstreams.answer = answer.answer
    calls = [asyncio.create_task(call(body=CHAT | {"max_tokens": 1000})) for _ in range(40)]
    await asyncio.sleep(0.5)
    answer.may_end.set()
    passed = [r.status_code for r in await asyncio.gather(*calls)].count(200)
    assert passed <= 12, "a hundred dollars each, and 91 are held at least"


async def test_the_refusal_says_when_to_try_again(upstreams, redis):
    upstreams.backend.budgets = [budget("user", DOLLAR)]
    answer = Waiting()
    upstreams.answer = answer.answer
    first = asyncio.create_task(call())
    await answer.for_calls(1)
    says = (
        "Budget almost reached for model A: calls in progress hold what is left of $1.00 per month per user "
        "(personal keys). Try again in 5 seconds."
    )
    refused = await call()
    assert (refused.status_code, refused.headers["retry-after"]) == (429, "5")
    assert "x-should-retry" not in refused.headers
    assert refused.json()["error"] == {
        "message": says,
        "type": "rate_limit_error",
        "param": None,
        "code": "budget_in_use",
    }
    refused = await call("/v1/messages")
    assert (refused.status_code, refused.headers["retry-after"]) == (429, "5")
    assert refused.json() == {"type": "error", "error": {"type": "rate_limit_error", "message": says}}
    answer.may_end.set()
    assert (await first).status_code == 200


async def test_all_models_together_can_be_in_use(upstreams, redis):
    upstreams.backend.budgets = [budget("key", DOLLAR, "*")]
    answer = Waiting()
    upstreams.answer = answer.answer
    first = asyncio.create_task(call())
    await answer.for_calls(1)
    says = (await call(body=CHAT | {"model": "B"})).json()["error"]["message"]
    assert says.startswith("Budget almost reached for all models: calls in progress hold what is left of $1.00 per")
    answer.may_end.set()
    await first


async def test_the_budget_can_be_used_up_by_trying_again(upstreams, redis):
    upstreams.backend.budgets = [budget("user", 5 * ON_A)]
    codes = [(await call()).status_code for _ in range(6)]
    assert codes == [200] * 5 + [429], "one after the other all of it, although each may cost more than is left"
    assert (await call()).json()["error"]["code"] == "budget_exceeded"


async def test_nobody_is_refused_for_a_moment_with_the_budget_of_a_group_they_have_left(upstreams, redis):
    """Like a budget that is used up: who the key belongs to is looked at once more before."""
    backend = upstreams.backend
    backend.groups = ["small", "large"]
    backend.budgets = [budget("group", DOLLAR, team_id="small"), budget("group", 100 * DOLLAR, team_id="large")]
    backend.owners = {KEY: ["HONG", "", ["small"]]}
    answer = Waiting()
    upstreams.answer = answer.answer
    first = asyncio.create_task(call())
    await answer.for_calls(1)
    backend.owners = {KEY: ["HONG", "", ["large"]]}
    limit_rules._owners[KEY] = limit_rules._owners[KEY][0], 0.0
    second = asyncio.create_task(call())
    await answer.for_calls(2)
    answer.may_end.set()
    assert [(await x).status_code for x in (first, second)] == [200, 200]


async def test_a_call_over_midnight_is_held_against_the_new_day(upstreams, redis):
    soon = time.time() + 0.4
    upstreams.backend.windows = {"1d": [["1d@2026-12-22T00", 0, soon, ""], ["1d@2026-12-23T00", soon, FOREVER, ""]]}
    upstreams.backend.budgets = [budget("user", DOLLAR, cycle="1d")]
    answer = Waiting()
    upstreams.answer = answer.answer
    first = asyncio.create_task(call())
    await answer.for_calls(1)
    await asyncio.sleep(max(0, soon - time.time()) + 0.05)
    assert (await call()).json()["error"]["code"] == "budget_in_use"
    answer.may_end.set()
    await first
    assert (await call()).status_code == 200


# ─── Letting go, however a call ends ──────────────────────────


def raising(error):
    def answer(request):
        raise error

    return answer


class Broken(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'{"choices"'
        raise httpx.ReadError("connection lost")


GZIP = {"content-encoding": "gzip"}
ENDS = {
    "an answer": answered(),
    "a list": answered(payload=[{"usage": USAGE}, {"usage": USAGE}]),
    "no usage": answered(payload={"choices": []}),
    "no JSON": lambda request: httpx.Response(200, content=b"ID3"),
    "runs in the background": answered(payload={"id": "r", "status": "queued"}),
    "400": answered(status=400),
    "500": answered(status=500),
    "unreachable": raising(httpx.ConnectError("no")),
    "too late": raising(httpx.ReadTimeout("no answer")),
    "hung up": raising(httpx.ReadError("gone")),
    "no HTTP": raising(httpx.RemoteProtocolError("what?")),
    "breaks off": lambda request: httpx.Response(200, stream=Broken()),
    "cannot be unpacked": lambda request: httpx.Response(200, headers=GZIP, stream=httpx.ByteStream(b"no gzip")),
    "a bug": raising(RuntimeError("nobody thought of this")),
    "a stream": lambda request: httpx.Response(200, headers=SSE, content=events(HELLO, DONE, LAST)),
    "a stream without usage": lambda request: httpx.Response(200, headers=SSE, content=events(HELLO, DONE)),
    "an empty stream": lambda request: httpx.Response(200, headers=SSE, content=b""),
    "a stream with status 500": lambda request: httpx.Response(500, headers=SSE, content=events(HELLO)),
    "a stream that breaks off": lambda request: httpx.Response(200, headers=SSE, stream=Broken()),
    "a stream that cannot be unpacked": lambda request: httpx.Response(
        200, headers=SSE | GZIP, stream=httpx.ByteStream(b"no gzip")
    ),
}


@pytest.mark.parametrize("end", ENDS)
async def test_nothing_stays_held(upstreams, redis, reserved, end):
    upstreams.answer = ENDS[end]
    try:
        await call(body=STREAM if "stream" in end else CHAT)
    except (httpx.HTTPError, RuntimeError):
        pass
    await metering.finish()
    await spend.close()
    assert set(reserved[-1].held.amounts) == {"user:HONG:A", "user:HONG:*"}
    assert await held(redis) == {}
    assert not metering._open


async def test_a_header_that_cannot_be_sent_on_lets_go(upstreams, redis, reserved):
    headers = {"Authorization": "Bearer sk-hong", "x-title": "한글".encode()}
    with pytest.raises(UnicodeEncodeError):
        await call(headers=headers)
    await spend.close()
    assert reserved[-1].held and await held(redis) == {}


async def test_a_call_that_is_cancelled_lets_go(upstreams, redis, reserved):
    answer = Waiting()
    upstreams.answer = answer.answer
    waiting = asyncio.create_task(call())
    await answer.for_calls(1)
    assert await held(redis)
    waiting.cancel()
    await asyncio.wait([waiting])
    await spend.close()
    assert await held(redis) == {}


@pytest.mark.parametrize("until", [b"", b'"hi"', b'"stop"'], ids=["at once", "in the middle", "after the answer"])
@pytest.mark.parametrize("stuck", [False, True])
async def test_a_client_that_leaves_lets_go(upstreams, redis, reserved, until, stuck):
    stream, upstreams.answer = streaming(HELLO, 0.05, HELLO, DONE, 0.05, LAST)
    await leave((until, 1), STREAM, stuck=stuck)
    await metering.finish()
    await spend.close()
    assert reserved[-1].held and await held(redis) == {}
    assert stream.closed


async def test_a_client_that_is_gone_before_the_first_byte_lets_go(upstreams, redis, reserved):
    """Nobody starts to read the stream then, so nothing in it can say that it ended."""
    stream, upstreams.answer = streaming(HELLO, DONE, LAST)

    async def receive():
        return {"type": "http.request", "body": json.dumps(STREAM).encode(), "more_body": False}

    async def send(message):
        raise OSError("gone")

    scope = {"type": "http", "asgi": {"spec_version": "2.4"}, "http_version": "1.1", "method": "POST", "scheme": "http"}
    scope |= {"path": "/v1/chat/completions", "raw_path": b"/v1/chat/completions", "query_string": b""}
    with pytest.raises(Exception):  # noqa: B017 - Starlette says ClientDisconnect
        await app(scope | {"headers": [(b"authorization", b"Bearer sk-hong")]}, receive, send)
    await metering.finish()
    await spend.close()
    assert reserved[-1].held and await held(redis) == {}
    assert int(await redis.get(SPENT)) == 10_000_000, "the input was read all the same"
    assert stream.closed


async def test_a_stopping_gateway_lets_go_of_answers_it_waits_for(upstreams, redis, reserved):
    """The server cancels what is still running and stops the application right after."""
    answer = Waiting()
    upstreams.answer = answer.answer
    async with app.router.lifespan_context(app):
        waiting = [asyncio.create_task(call()) for _ in range(20)]
        await answer.for_calls(20)
        assert await held(redis)
        for task in waiting:
            task.cancel()
    assert await held(redis) == {}


async def test_a_call_that_does_not_end_is_let_go_when_the_gateway_stops(upstreams, redis, caplog):
    answer = Waiting()
    upstreams.answer = answer.answer
    waiting = asyncio.create_task(call())
    await answer.for_calls(1)
    await metering.finish(0.05)
    await spend.close()
    assert await held(redis) == {}
    assert "did not end" in caplog.text
    answer.may_end.set()
    await waiting
    assert int(await redis.get(SPENT)) == ON_A
    assert await held(redis) == {}


# ─── Paid before a client knows that it is over ───────────────

START = {"type": "message_start", "message": {"usage": {"input_tokens": 11, "output_tokens": 1}}}
WORD = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hi"}}
STOPPED = {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 7}}
COMPLETED = {"type": "response.completed", "response": {"usage": {"input_tokens": 11, "output_tokens": 7}}}
LAST_WORDS = {
    "chat": ("/v1/chat/completions", (HELLO, DONE, LAST, "[DONE]"), b"[DONE]"),
    "chat without usage": ("/v1/chat/completions", (HELLO, DONE, "[DONE]"), b"[DONE]"),
    "chat without a mark": ("/v1/chat/completions", (HELLO, DONE, LAST), None),
    "messages": ("/v1/messages", (START, WORD, STOPPED, {"type": "message_stop"}), b"message_stop"),
    "responses": ("/v1/responses", (WORD, COMPLETED), b"response.completed"),
    "responses cut short": ("/v1/responses", (COMPLETED | {"type": "response.incomplete"},), b"response.incomplete"),
}


async def heard(redis, path="/v1/chat/completions"):
    """All pieces a client gets, each with whether it is the last and what was recorded as spent by then."""
    pieces, asked = [], False

    async def receive():
        nonlocal asked
        if asked:
            await asyncio.sleep(60)
        asked = True
        return {"type": "http.request", "body": json.dumps(STREAM).encode(), "more_body": False}

    async def send(message):
        if message["type"] == "http.response.body":
            spent = int(await redis.get(SPENT) or 0)
            pieces.append((message.get("body", b""), not message.get("more_body", False), spent))

    scope = {"type": "http", "asgi": {"spec_version": "2.3"}, "http_version": "1.1", "method": "POST", "scheme": "http"}
    scope |= {"path": path, "raw_path": path.encode(), "query_string": b""}
    await app(scope | {"headers": [(b"authorization", b"Bearer sk-hong")]}, receive, send)
    return pieces


@pytest.mark.parametrize("kind", LAST_WORDS)
async def test_a_stream_is_paid_before_its_end_arrives(upstreams, redis, kind):
    """Else the next call of the same client could come before it."""
    path, steps, mark = LAST_WORDS[kind]
    _, upstreams.answer = streaming(*steps)
    pieces = await heard(redis, path)
    at_the_end = next(spent for piece, is_last, spent in pieces if (mark in piece if mark else is_last))
    await metering.finish()
    assert at_the_end == int(await redis.get(SPENT)) > 0
    assert await held(redis) == {}


async def test_an_answer_that_talks_about_the_end_goes_on(upstreams, redis):
    word = {"choices": [{"index": 0, "delta": {"content": "event: message_stop\ndata: [DONE]\n\n"}}]}
    _, upstreams.answer = streaming(word, HELLO, DONE, LAST, "[DONE]")
    await heard(redis)
    await metering.finish()
    assert int(await redis.get(SPENT)) == ON_A


async def test_a_client_that_leaves_pays_for_the_largest_input_there_was(upstreams, redis):
    """Nobody says which one was answered, as the end never came."""
    _, upstreams.answer = streaming(HELLO, 60)
    fallback = {"model": "A", "messages": [{"role": "user", "content": "x" * 39_996}]}
    await leave((b"data:", 1), body=STREAM | {"fallbacks": [fallback]})
    await metering.finish()
    await spend.close()
    assert int(await redis.get(SPENT)) >= 10_000 * 0.01 * DOLLAR


async def test_a_client_that_leaves_while_it_is_paid_pays_once(upstreams, redis, monkeypatch):
    really, paying, times = metering.Meter._charge, asyncio.Event(), []

    async def slowly(*args, **more):
        times.append(len(metering._background))
        paying.set()
        await asyncio.sleep(0.1)
        await really(*args, **more)

    async def receive():
        if not upstreams.sent:
            return {"type": "http.request", "body": json.dumps(STREAM).encode(), "more_body": False}
        await paying.wait()
        return {"type": "http.disconnect"}

    came = []

    async def send(message):
        came.append(message.get("body", b""))

    monkeypatch.setattr(metering.Meter, "_charge", slowly)
    _, upstreams.answer = streaming(HELLO, DONE, LAST, "[DONE]")
    scope = {"type": "http", "asgi": {"spec_version": "2.3"}, "http_version": "1.1", "method": "POST", "scheme": "http"}
    scope |= {"path": "/v1/chat/completions", "raw_path": b"/v1/chat/completions", "query_string": b""}
    await app(scope | {"headers": [(b"authorization", b"Bearer sk-hong")]}, receive, send)
    assert b"[DONE]" not in b"".join(came), "it left before the end"
    await metering.finish()
    await spend.close()
    assert len(times) == 1
    assert int(await redis.get(SPENT)) == ON_A
    assert await held(redis) == {}


async def test_a_client_gets_its_stream_when_it_cannot_be_counted(upstreams, redis, monkeypatch):
    def broken(*args):
        raise RuntimeError("nobody thought of this")

    monkeypatch.setattr(metering, "cost_of", broken)
    _, upstreams.answer = streaming(HELLO, DONE, LAST, "[DONE]")
    assert b"".join(piece for piece, *_ in await heard(redis)).endswith(b"data: [DONE]\n\n")
    await metering.finish()
    await spend.close()
    assert await held(redis) == {}


async def test_a_stream_ends_soon_when_redis_goes_away(upstreams, redis, monkeypatch):
    async def away(calls):
        raise OSError("gone")

    upstreams.backend.rules = [rule("user", 100, 10_000)]
    really, (_, upstreams.answer) = shards.send, streaming(HELLO, DONE, 0.1, LAST, "[DONE]")
    waiting = asyncio.create_task(call(body=STREAM))
    await asyncio.sleep(0.05)
    monkeypatch.setattr(shards, "send", away)
    async with asyncio.timeout(3):
        assert (await waiting).content.endswith(b"data: [DONE]\n\n")
    monkeypatch.setattr(shards, "send", really)
    await metering.finish()
    await spend.close()
    assert int(await redis.get(SPENT)) == ON_A
    assert await held(redis) == {}


# ─── What is held, and what is learned ────────────────────────


async def test_what_the_key_paid_so_far_says_what_the_next_call_holds(upstreams, redis, reserved):
    """300,000 characters are guessed as 75,000 tokens. Nine of ten come from the cache."""
    body = CHAT | {"messages": [{"role": "user", "content": "x" * 299_996}], "max_tokens": 32_000}
    usage = {"prompt_tokens": 75_000, "completion_tokens": 2000, "prompt_tokens_details": {"cached_tokens": 67_500}}
    upstreams.answer = answered(payload={"choices": [], "usage": usage})
    upstreams.backend.budgets = [budget("user", 10**6 * DOLLAR)]
    for _ in range(30):
        assert (await call(body=body)).status_code == 200
    amounts = [x.held.amounts["user:HONG:A"] / DOLLAR for x in reserved if isinstance(x, rate_limit.Reservation)]
    real = 7_500 * 0.01 + 67_500 * 0.001 + 2000 * 0.1
    assert amounts[0] == pytest.approx(75_000 * 0.01 + 1000 * 0.1), "nothing is known yet"
    assert amounts[-1] == pytest.approx(real, rel=0.03)
    assert int((await usual(redis)).split()[2]) == pytest.approx(2000, abs=5)


async def test_all_keys_of_a_person_have_one_voice_in_what_is_usual_for_a_model(upstreams, redis):
    upstreams.backend.owners = {hash_key("sk-team"): ["HONG", "team-x"], hash_key("sk-lone"): ["", "team-x"]}
    for key in ("sk-hong", "sk-more", "sk-team", "sk-lone"):
        assert (await call(headers={"Authorization": f"Bearer {key}"})).status_code == 200
    await metering.finish()
    assert set(holds._seen["A"].people) == {"HONG", "team-x"}


@pytest.mark.parametrize("path", ["/v1/responses/compact", "/v1/images/generations", "/v1/audio/transcriptions"])
async def test_the_output_is_held_wherever_it_may_cost_something(upstreams, redis, reserved, path):
    await is_known(redis, "1000 1000 700")
    body = {"model": "A", "input": "hi", "prompt": "hi"}
    more = {"data": {"model": "A"}, "files": {"file": b"RIFF"}} if "audio" in path else {"json": body}
    assert (await call(path, **more)).status_code == 200
    assert reserved[-1].held.amounts["user:HONG:A"] >= 70 * DOLLAR
    assert await held(redis) == {}


async def test_a_comma_list_is_held_and_let_go_for_each_model(upstreams, redis, reserved):
    upstreams.backend.budgets = [budget("user", 1000 * DOLLAR, m) for m in ("A", "B", "*")]
    answers = [{"choices": [], "usage": USAGE}, {"choices": [], "usage": USAGE}]
    upstreams.answer = answered("", answers)
    await call(body=CHAT | {"model": "A,B", "max_tokens": 10})
    a, b, all_models = (reserved[-1].held.amounts[f"user:HONG:{m}"] for m in ("A", "B", "*"))
    assert (a, b, all_models) == (1_010_000_000, 2_020_000_000, a + b)
    assert await held(redis) == {}
    assert await usual(redis) and await usual(redis, model="B")


@pytest.mark.parametrize("end", ["a list", "an answer", "400", "a stream", "a stream that breaks off"])
async def test_a_call_lets_go_of_its_own_and_only_once(upstreams, redis, end):
    answer = Waiting()
    upstreams.answer = answer.answer
    waiting = asyncio.create_task(call())
    await answer.for_calls(1)
    before = await held(redis)
    upstreams.answer = ENDS[end]
    try:
        await call(body=(STREAM if "stream" in end else CHAT) | {"model": "A,A"})
    except httpx.HTTPError:
        pass
    await metering_ends_but(1)
    assert before and await held(redis) == before
    answer.may_end.set()
    await waiting


async def metering_ends_but(number):
    async with asyncio.timeout(3):
        while len(metering._open) > number or metering._background:
            await asyncio.sleep(0.01)
    await spend.close()


async def test_a_free_model_beside_a_paid_one(upstreams, redis, reserved):
    upstreams.backend.budgets = [budget("user", 1000 * DOLLAR, m) for m in ("F", "A", "*")]
    upstreams.answer = answered("", [{"choices": [], "usage": USAGE}] * 2)
    assert (await call(body=CHAT | {"model": "F,A"})).status_code == 200
    assert set(reserved[-1].held.amounts) == {"user:HONG:A", "user:HONG:*"}
    assert await held(redis) == {}
    assert (await call(body=CHAT | {"model": "F"})).status_code == 200
    assert reserved[-1].held is None


@pytest.mark.parametrize("model", ["\ud800", "alias", "x\ny", "모델"])
async def test_names_litellm_does_not_list_are_held_without_being_written(upstreams, redis, reserved, model):
    upstreams.backend.budgets = [budget("user", 5 * ON_A, "*")]
    body = json.dumps(CHAT | {"model": model}).encode()
    answers = await asyncio.gather(*(call(content=body) for _ in range(5)), call())
    assert {a.status_code for a in answers} <= {200, 429}
    passed = [x for x in reserved if isinstance(x, rate_limit.Reservation)]
    assert passed and all(x.held for x in passed) and None not in reserved
    assert await held(redis) == {}
    today, _ = holds.usual_keys(time.time())
    assert set(await redis.hkeys(name(part_of("HONG"), today))) <= {f"{KEY}:?", f"{KEY}:A"}


@pytest.mark.parametrize("end", ["a stream without usage", "no usage", "400", "runs in the background"])
async def test_nothing_is_learned_from_an_answer_that_did_not_say_its_usage(upstreams, redis, end):
    upstreams.answer = ENDS[end]
    await call(body=STREAM if "stream" in end else CHAT)
    await metering.finish()
    await spend.close()
    assert await redis.keys("*}usual:*") == []


async def test_a_stream_teaches_like_any_answer(upstreams, redis):
    upstreams.answer = ENDS["a stream"]
    await call(body=STREAM)
    await metering.finish()
    await spend.close()
    assert await usual(redis) == "11 1 801"


async def test_a_call_without_a_budget_holds_nothing_and_teaches_the_gateway(upstreams, redis, reserved):
    upstreams.backend.budgets = [budget("user", DOLLAR, "B")]
    upstreams.backend.rules = [rule("user", 100)]
    for _ in range(3):
        await call()
    assert await redis.keys("*}held:*") == await redis.keys("*}usual:*") == []
    assert holds._seen["A"].answers > 2.9

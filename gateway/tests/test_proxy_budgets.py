"""Budgets through the gateway: backend, LiteLLM and the model server are played, Redis is real."""

import asyncio
import json
import time

import httpx
import pytest
from limit_state import CHAT, FOREVER, HELLO, LAST, MONTH, USAGE, budget, call, events, rule

from app import limit_rules, metering, spend
from app.limit_rules import hash_key
from app.main import app
from app.shards import name, part_of

DOLLAR = 10**9
KEY = hash_key("sk-hong")
DONE = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
STREAM = CHAT | {"stream": True}
# Dollars per token of input, output, cache read and cache write.
PRICES = {"a1": [0.01, 0.1, 0.001, 0.02], "b1": [0.02, 0.2, 0.002, 0.04]}
ON_A, ON_B = 810_000_000, 1_620_000_000  # what USAGE costs there


@pytest.fixture(autouse=True)
def sold(upstreams):
    """Two models with prices, and no rules."""
    upstreams.backend.rules = []
    upstreams.backend.names = {"models": ["A", "B"], "by_deployment_id": {"a1": "A", "b1": "B"}, "by_target": {}}
    upstreams.backend.prices = PRICES
    upstreams.answer = answered()
    return upstreams


def bearer(key):
    return {"Authorization": f"Bearer {key}"}


def answered(deployment="a1", payload=None, **more):
    payload = {"choices": [], "usage": USAGE} if payload is None else payload
    headers = {"x-litellm-model-id": deployment} if deployment else {}
    return lambda request: httpx.Response(200, headers=headers, json=payload, **more)


async def recorded(redis):
    """What goes to the portal: model, deployment, money, requests and the four kinds of tokens. By key."""
    now = time.time()
    found = {}
    for unwritten in await redis.keys("*}spend"):
        for field, numbers in (await redis.hgetall(unwritten)).items():
            at, key, user, team, model, deployment = json.loads(field)
            assert at % 900 == 0 and now - 1800 < at <= now
            found.setdefault((key, user, team), []).append([model, deployment, *map(int, numbers.split())])
    return {who: sorted(rows) for who, rows in found.items()}


async def of_hong(redis):
    return (await recorded(redis)).get((KEY, "HONG", ""), [])


def of_hongs(key):
    """The name of what Redis has of the personal keys of HONG."""
    return name(part_of("HONG"), key)


async def eventually(read, *args):
    """What is counted beside the response, once it is there."""
    for _ in range(300):
        if found := await read(*args):
            return found
        await asyncio.sleep(0.01)
    return found


# ─── Blocking ─────────────────────────────────────────────────


async def test_personal_and_team_keys_have_their_own_budget(upstreams, redis):
    personal, team, glm = hash_key("sk-personal-1"), hash_key("sk-team-x"), CHAT | {"model": "glm-5"}
    backend = upstreams.backend
    backend.names["models"] = ["glm-5", "A"]
    backend.owners = {personal: ["HONG", ""], team: ["HONG", "team-x"]}
    backend.budgets = [budget("user", 50 * DOLLAR, "glm-5"), budget("team_user", 80 * DOLLAR, "glm-5")]
    backend.totals = {
        ("user", "", "HONG", "", "glm-5"): 55 * DOLLAR,
        ("team_user", "team-x", "HONG", "", "glm-5"): 40 * DOLLAR,
    }
    blocked = await call(body=glm, headers=bearer("sk-personal-1"))
    assert blocked.status_code == 429
    assert blocked.json()["error"] == {
        "message": "Budget reached for model glm-5: $50.00 per month per user (personal keys). "
        "It starts again on 2027-01-01.",
        "type": "rate_limit_error",
        "param": None,
        "code": "budget_exceeded",
    }
    assert blocked.headers["x-should-retry"] == "false"
    assert "retry-after" not in blocked.headers
    assert upstreams.sent == []
    assert (await call(body=glm, headers=bearer("sk-team-x"))).status_code == 200
    assert (await call(body=CHAT, headers=bearer("sk-personal-1"))).status_code == 200


async def test_the_budget_of_a_group_is_for_each_person_in_it(upstreams, redis):
    backend = upstreams.backend
    backend.groups = ["developers", "everyone"]
    backend.budgets = [
        budget("user", 5 * DOLLAR),
        budget("group", ON_A, team_id="everyone"),
        budget("group", 2 * ON_A, team_id="developers"),
    ]
    hong, kim = hash_key("sk-hong"), hash_key("sk-kim")
    backend.owners = {hong: ["HONG", "", ["everyone"]], kim: ["KIM", "", ["everyone"]]}

    async def calls(key, times):
        return [(await call(headers=bearer(key))).status_code for _ in range(times)]

    assert await calls("sk-hong", 2) == [200, 429]
    assert await calls("sk-kim", 1) == [200], "what HONG spent is not KIM's"
    # In the next group HONG goes on with what was spent.
    backend.owners[hong] = ["HONG", "", ["everyone", "developers"]]
    limit_rules._owners.clear()
    assert await calls("sk-hong", 2) == [200, 429]
    blocked = await call(headers=bearer("sk-kim"))
    assert f"${ON_A / DOLLAR:,.2f} per month per user (personal keys)" in blocked.json()["error"]["message"]


async def test_the_answer_that_reaches_the_budget_is_the_last(upstreams, redis):
    upstreams.backend.budgets = [budget("user", DOLLAR)]
    assert [(await call()).status_code for _ in range(4)] == [200, 200, 429, 429]
    assert await redis.get(of_hongs(f"spent:{MONTH}:user:HONG:A")) == str(2 * ON_A)


async def test_all_models_together_have_a_budget_too(upstreams, redis):
    upstreams.backend.budgets = [budget("key", 2 * DOLLAR, "*")]
    assert (await call()).status_code == 200
    upstreams.answer = answered("b1")
    assert (await call(body=CHAT | {"model": "B"})).status_code == 200
    blocked = await call()
    assert blocked.json()["error"]["message"] == (
        "Budget reached for all models: $2.00 per month per key. It starts again on 2027-01-01."
    )


@pytest.mark.parametrize(
    ("cycle", "window", "says"),
    [
        ("1d", ["1d@2026-12-23T00", "2026-12-24"], "per day per key. It starts again on 2026-12-24."),
        ("7d", ["7d@2026-12-21T00", "2026-12-28"], "per week per key. It starts again on 2026-12-28."),
        ("10d@2026-12-20", ["10d@2026-12-20T00", "2026-12-30"], "per 10 days per key. It starts again on 2026-12-30."),
        (
            "1h",
            ["1h@2026-12-23T12", "2026-12-23T13:00:00+09:00"],
            "per hour per key. It starts again at 13:00 on 2026-12-23 (UTC+09:00).",
        ),
        (
            "6h",
            ["6h@2026-12-23T18", "2026-12-24T00:00:00+09:00"],
            "per 6 hours per key. It starts again at 00:00 on 2026-12-24 (UTC+09:00).",
        ),
    ],
)
async def test_the_refusal_says_the_period(upstreams, redis, cycle, window, says):
    upstreams.backend.windows = {cycle: [[window[0], 0, FOREVER, window[1]]]}
    upstreams.backend.budgets = [budget("key", 5 * DOLLAR, cycle=cycle)]
    upstreams.backend.totals = {("key", "", "", KEY, "A"): 5 * DOLLAR}
    assert (await call()).json()["error"]["message"] == f"Budget reached for model A: $5.00 {says}"


async def test_a_day_and_a_month_hold_the_same_key(upstreams, redis):
    upstreams.backend.budgets = [budget("key", DOLLAR, cycle="1d"), budget("key", 50 * DOLLAR, "*")]
    assert [(await call()).status_code for _ in range(3)] == [200, 200, 429]
    assert (await call(body=CHAT | {"model": "B"})).status_code == 200, "only model A has a budget per day"
    today = "1d@2026-12-23T00"
    assert await redis.mget(of_hongs(f"spent:{today}:key:{KEY}:A"), of_hongs(f"spent:{MONTH}:key:{KEY}:*")) == [
        str(2 * ON_A),
        str(3 * ON_A),
    ]


async def test_messages_answers_in_its_own_format(upstreams, redis):
    upstreams.backend.budgets = [budget("team", 1234 * DOLLAR, "*"), budget("user", 0)]
    blocked = await call("/v1/messages")
    assert blocked.status_code == 429
    assert blocked.json() == {
        "type": "error",
        "error": {
            "type": "rate_limit_error",
            "message": "Budget reached for model A: $0.00 per month per user (personal keys). "
            "It starts again on 2027-01-01.",
        },
    }


async def test_a_blocked_call_uses_no_rpm(upstreams, redis):
    upstreams.backend.rules = [rule("user", 2)]
    upstreams.backend.budgets = [budget("user", 0)]
    assert [(await call()).json()["error"]["code"] for _ in range(4)] == ["budget_exceeded"] * 4
    assert await redis.keys("*}limit:*") == []


async def test_every_model_a_request_names_needs_money_left(upstreams, redis):
    upstreams.backend.budgets = [budget("user", 0, "B")]
    assert (await call()).status_code == 200
    assert (await call(body=CHAT | {"fallbacks": ["B"]})).status_code == 429


async def test_what_was_spent_before_counts_from_the_first_call(upstreams, redis):
    upstreams.backend.budgets = [budget("user", 50 * DOLLAR)]
    upstreams.backend.totals = {("user", "", "HONG", "", "A"): 50 * DOLLAR}
    assert (await call()).status_code == 429
    assert upstreams.backend.asked_totals == [[("user", "", "HONG", "", "A")]]
    assert (await call()).status_code == 429
    assert len(upstreams.backend.asked_totals) == 1


async def test_a_backend_without_totals_blocks_nobody(upstreams, redis):
    upstreams.backend.budgets = [budget("user", 0)]
    upstreams.backend.failing = {"spend-totals"}
    assert (await call()).status_code == 200
    assert await of_hong(redis) == [["A", "a1", ON_A, 1, 11, 7, 0, 0]]


async def test_a_backend_older_than_the_gateway_limits_as_before(upstreams, redis):
    upstreams.backend.rules = [rule("user", 2)]
    upstreams.backend.windows = None
    assert [(await call()).status_code for _ in range(3)] == [200, 200, 429]
    assert await recorded(redis) == {}


async def test_limits_stay_on_while_only_the_totals_cannot_be_read(upstreams, redis):
    upstreams.backend.rules = [rule("key", 1)]
    upstreams.backend.budgets = [budget("user", 50 * DOLLAR)]
    upstreams.backend.failing = {"spend-totals"}
    for key in ("sk-1", "sk-2"):
        assert [(await call(headers=bearer(key))).status_code for _ in range(2)] == [200, 429]
    assert {who[1] for who in await recorded(redis)} == {"HONG"}


async def test_what_a_key_spent_before_its_owner_was_known_reaches_the_users_total(upstreams, redis, monkeypatch):
    monkeypatch.setattr(spend, "_ROUND", 0)
    upstreams.backend.budgets = [budget("user", ON_A)]
    upstreams.backend.failing = {"key-owners"}
    assert (await call()).status_code == 200
    limit_rules.forget()
    upstreams.backend.failing = set()
    await call(headers=bearer("sk-second"), body=CHAT | {"model": "B"})
    await redis.set(of_hongs(f"spent:{MONTH}:user:HONG:A"), 0)
    # The portal finds the owner when it writes the cost down.
    upstreams.backend.totals = {("user", "", "HONG", "", "A"): ON_A}
    await spend.catch_up()
    assert (await call()).status_code == 429


async def test_spend_goes_on_after_redis_was_emptied(upstreams, redis):
    upstreams.backend.budgets = [budget("user", 50 * DOLLAR)]
    upstreams.backend.totals = {("user", "", "HONG", "", "A"): 49 * DOLLAR}

    class Emptied(httpx.AsyncByteStream):
        async def __aiter__(self):
            await redis.flushall()
            yield json.dumps({"choices": [], "usage": USAGE}).encode()

    upstreams.answer = lambda request: httpx.Response(200, stream=Emptied(), headers={"x-litellm-model-id": "a1"})
    assert (await call()).status_code == 200
    assert await redis.keys("*}spent:*") == [], "not started at the money of one answer"
    upstreams.answer = answered()
    assert (await call()).status_code == 200
    assert await redis.get(of_hongs(f"spent:{MONTH}:user:HONG:A")) == str(49 * DOLLAR + ON_A)


# ─── What an answer costs, and whom ───────────────────────────


async def test_a_model_without_rules_is_recorded(upstreams, redis):
    await call()
    assert await recorded(redis) == {(KEY, "HONG", ""): [["A", "a1", ON_A, 1, 11, 7, 0, 0]]}


async def test_a_fallback_is_paid_once_by_the_model_that_answered(upstreams, redis):
    upstreams.answer = answered("b1")
    await call(body=CHAT | {"fallbacks": ["B"]})
    assert await of_hong(redis) == [["B", "b1", ON_B, 1, 11, 7, 0, 0]]


async def test_nobody_names_a_cheap_model_beside_the_one_that_is_called(upstreams, redis):
    """LiteLLM's chat route calls the models of the query. By the body these answers would cost half."""
    upstreams.answer = answered(None, [{"choices": [], "usage": USAGE}] * 2)
    refused = await call("/v1/chat/completions?model=B,B", CHAT | {"model": "A,A"})
    assert (refused.status_code, refused.json()["error"]["code"]) == (400, "ambiguous_model")
    assert not upstreams.sent
    assert await of_hong(redis) == []


async def test_every_answer_to_a_comma_list_is_paid_by_its_model(upstreams, redis):
    answers = [{"choices": [], "usage": USAGE}, {"choices": [], "usage": USAGE | {"completion_tokens": 1}}]
    upstreams.answer = answered("", answers)
    await call(body=CHAT | {"model": "A,B"})
    assert await of_hong(redis) == [["A", "", ON_A, 1, 11, 7, 0, 0], ["B", "", 420_000_000, 1, 11, 1, 0, 0]]


async def test_messages_counts_cached_input_apart(upstreams, redis):
    usage = {"input_tokens": 10, "output_tokens": 1, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 5}
    upstreams.answer = answered(payload={"type": "message", "content": [], "usage": usage})
    await call("/v1/messages")
    assert await of_hong(redis) == [["A", "a1", 400_000_000, 1, 10, 1, 100, 5]]


def refuse(request):
    raise httpx.ConnectError("no")


@pytest.mark.parametrize(
    "answer",
    [
        lambda request: httpx.Response(400, json={"error": {}, "usage": USAGE}),
        lambda request: httpx.Response(500, json={"error": {}}),
        refuse,
        lambda request: httpx.Response(
            500, content=events(HELLO, LAST), headers={"content-type": "text/event-stream"}
        ),
    ],
    ids=["400", "500", "unreachable", "a stream with status 500"],
)
async def test_a_failed_request_costs_nothing(upstreams, redis, answer):
    upstreams.answer = answer
    await call(body=STREAM)
    await metering.finish()
    await spend.close()
    assert await recorded(redis) == {}


async def test_an_answer_without_tokens_is_not_recorded(upstreams, redis):
    upstreams.answer = lambda request: httpx.Response(200, content=b"ID3", headers={"content-type": "audio/mpeg"})
    assert (await call("/v1/audio/speech", {"model": "A", "input": "hi"})).content == b"ID3"
    assert await recorded(redis) == {}


async def test_a_background_response_costs_what_was_expected(upstreams, redis):
    upstreams.answer = answered(payload={"id": "r", "status": "queued", "usage": None})
    await call("/v1/responses", {"model": "A", "input": "x" * 400, "max_output_tokens": 50, "background": True})
    assert await of_hong(redis) == [["A", "a1", 6_000_000_000, 1, 100, 50, 0, 0]]


async def test_an_answer_that_ends_in_the_next_period_counts_there(upstreams, redis):
    january = "1mo@2027-01-01T00"
    soon = time.time() + 0.2
    upstreams.backend.windows = {"1mo": [[MONTH, 0, soon, ""], [january, soon, FOREVER, ""]]}
    upstreams.backend.budgets = [budget("user", 50 * DOLLAR)]
    await redis.set(of_hongs(f"spent:{january}:user:HONG:A"), 0)

    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            await asyncio.sleep(0.3)
            yield json.dumps({"choices": [], "usage": USAGE}).encode()

    upstreams.answer = lambda request: httpx.Response(200, stream=Slow())
    await call()
    totals = [of_hongs(f"spent:{month}:user:HONG:A") for month in (MONTH, january)]
    assert await redis.mget(totals) == ["0", str(ON_A)]


async def test_a_key_nobody_knows_yet_is_recorded_without_an_owner(upstreams, redis):
    upstreams.backend.failing = {"key-owners"}
    assert (await call()).status_code == 200
    assert await recorded(redis) == {(KEY, None, None): [["A", "a1", ON_A, 1, 11, 7, 0, 0]]}


# ─── Streams ──────────────────────────────────────────────────


class Stream(httpx.AsyncByteStream):
    """Events, and seconds to wait between them."""

    def __init__(self, *steps):
        self.steps = steps
        self.closed = False

    async def __aiter__(self):
        for step in self.steps:
            if isinstance(step, float):
                await asyncio.sleep(step)
            elif isinstance(step, Exception):
                raise step
            else:
                yield events(step)

    async def aclose(self):
        self.closed = True


def streaming(*steps):
    stream = Stream(*steps)
    headers = {"content-type": "text/event-stream", "x-litellm-model-id": "a1"}
    return stream, lambda request: httpx.Response(200, stream=stream, headers=headers)


async def leave(until, body=STREAM, path="/v1/chat/completions", stuck=False):
    """Call, and hang up once ``until`` arrived so often. Returns what came, and how long the end took.

    ``stuck``: the client stops reading before it goes, so the gateway is sending and not reading.
    """
    what, times = until
    asked, gone, came, left_at = False, asyncio.Event(), b"", 0.0

    async def receive():
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal came, left_at
        came += message.get("body", b"")
        if came.count(what) >= times:
            left_at = left_at or time.perf_counter()
            gone.set()
            if stuck:
                await asyncio.sleep(60)

    scope = {"type": "http", "asgi": {"spec_version": "2.3"}, "http_version": "1.1", "method": "POST"}
    scope |= {"scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b""}
    await app(scope | {"headers": [(b"authorization", b"Bearer sk-hong")]}, receive, send)
    return came, time.perf_counter() - left_at


async def test_a_stream_counts_without_the_client_noticing(upstreams, redis):
    stream, upstreams.answer = streaming(HELLO, DONE, LAST, "[DONE]")
    assert (await call(body=STREAM)).content == events(HELLO, DONE, "[DONE]")
    assert json.loads(upstreams.sent[0].content)["stream_options"] == {"include_usage": True}
    assert await eventually(of_hong, redis) == [["A", "a1", ON_A, 1, 11, 7, 0, 0]]
    assert stream.closed


@pytest.mark.parametrize("stuck", [False, True])
async def test_hanging_up_after_the_answer_counts_the_real_tokens(upstreams, redis, stuck):
    stream, upstreams.answer = streaming(HELLO, DONE, 0.3, LAST, "[DONE]")
    came, took = await leave((b'"stop"', 1), stuck=stuck)
    assert b"usage" not in came
    assert took < 0.2, "the client does not wait for it"
    assert await eventually(of_hong, redis) == [["A", "a1", ON_A, 1, 11, 7, 0, 0]]
    await metering.finish()
    assert stream.closed


async def test_nobody_waits_long_for_the_usage(upstreams, redis, monkeypatch):
    monkeypatch.setattr(metering, "_READ_ON", 0.1)
    stream, upstreams.answer = streaming(HELLO, HELLO, DONE, 60.0, LAST)
    await leave((b'"stop"', 1))
    [row] = await eventually(of_hong, redis)
    assert row[2:] == [310_000_000, 1, 1, 3, 0, 0], "a roughly right answer, not nothing"
    await metering.finish()
    assert stream.closed


@pytest.mark.parametrize("stuck", [False, True])
async def test_hanging_up_in_the_middle_counts_what_was_sent(upstreams, redis, stuck):
    stream, upstreams.answer = streaming(*[HELLO, 0.001] * 100, LAST)
    body = STREAM | {"messages": [{"role": "user", "content": "x" * 400}]}
    await leave((b'"hi"', 40), body, stuck=stuck)
    [row] = await eventually(of_hong, redis)
    assert row[:2] == ["A", "a1"]
    # By length: 4 characters of the role, 400 of the text.
    assert row[4] == 101
    assert 40 <= row[5] <= 42
    assert row[2] == round((101 * 0.01 + row[5] * 0.1) * DOLLAR)
    await metering.finish()
    assert stream.closed


async def test_a_stream_that_never_said_its_usage_is_estimated(upstreams, redis):
    _, upstreams.answer = streaming(*[HELLO] * 5, DONE, "[DONE]")
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 9000}}
    await call(body=STREAM | {"messages": [{"role": "user", "content": [image]}]})
    [row] = await eventually(of_hong, redis)
    assert row[4:6] == [1000 + (len("user") + len("image_url")) // 4, 6]


async def test_a_stream_that_breaks_off_costs_what_it_sent(upstreams, redis):
    _, upstreams.answer = streaming(HELLO, HELLO, httpx.ReadError("connection lost"))
    with pytest.raises(httpx.ReadError):
        await call(body=STREAM)
    [row] = await eventually(of_hong, redis)
    assert row[4:6] == [1, 2]


async def test_messages_say_their_input_first(upstreams, redis):
    start = {"type": "message_start", "message": {"usage": {"input_tokens": 500, "output_tokens": 1}}}
    word = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hi"}}
    _, upstreams.answer = streaming(start, word, word, word, 60.0)
    await leave((b'"hi"', 3), path="/v1/messages")
    [row] = await eventually(of_hong, redis)
    assert row[4:6] == [500, 3]


async def test_the_budget_holds_for_streams_too(upstreams, redis):
    upstreams.backend.budgets = [budget("user", DOLLAR)]
    codes = []
    for _ in range(3):
        _, upstreams.answer = streaming(HELLO, DONE, LAST, "[DONE]")
        codes.append((await call(body=STREAM)).status_code)
        await metering.finish()
    assert codes == [200, 200, 429]


async def test_a_stream_that_is_cut_off_when_the_gateway_stops_is_counted(upstreams, redis):
    """The server cancels what is still running and stops the application right after."""
    stream, upstreams.answer = streaming(HELLO, HELLO, 30.0)
    async with app.router.lifespan_context(app):
        never = asyncio.create_task(leave((b"never", 1)))
        for _ in range(200):
            if upstreams.sent and never in asyncio.all_tasks() and metering._streams:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        never.cancel()
    [[model, deployment, nanos, requests, tokens, *_]] = await of_hong(redis)
    assert (model, deployment, requests) == ("A", "a1", 1) and nanos and tokens
    assert stream.closed

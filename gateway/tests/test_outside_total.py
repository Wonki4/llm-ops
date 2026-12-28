"""Models outside a person's total of all models. The total does not stop them, and they do not use it up."""

import asyncio
import json
import time

import httpx
import pytest
from limit_state import CHAT, FOREVER, MONTH, USAGE, budget, call, rule

from app import holds, limit_rules, rate_limit, shards, spend
from app.cost import Cost, Tokens
from app.holds import Call
from app.limit_rules import Budget, Owner, Window, budgets_for, hash_key, rules_for
from app.shards import name, part_of

DOLLAR = 10**9
KEY = hash_key("sk-hong")
HONG = Owner("HONG", "")
ONLY_A_OUT = budget("user", None, "A", outside=True)


def with_groups(backend, *groups):
    backend.owners = {KEY: ["HONG", "", list(groups)]}


async def held_to(*names):
    """What the budgets of a call to these models are, as scope, model and what that leaves out."""
    return [(b.scope, b.model, b.without) for b in await budgets_for("sk-hong", names)]


async def counted_for(model):
    return [(x.scope, x.model, x.without) for x in await rules_for("sk-hong", model)]


# ─── What a call is held against ──────────────────────────────


async def test_the_totals_do_not_hold_a_model_that_is_outside(backend):
    """Neither that of the person nor the one every personal key has."""
    backend.budgets = [budget("user", 10, "*"), budget("key", 20, "*"), ONLY_A_OUT]
    backend.rules = [rule("user", 5, model="*"), rule("key", 6, model="*")]
    assert await held_to("A") == await counted_for("A") == []
    both = [("user", "*", ("A",)), ("key", "*", ("A",))]
    assert await held_to("B") == await counted_for("B") == both
    assert await held_to("A", "B") == await held_to("B", "A") == both, "it may end at B"
    for unknown in ("no-such-model", "x" * 100_000):
        assert await held_to(unknown) == await counted_for(unknown) == both


async def test_its_own_values_hold_it_all_the_same(backend):
    backend.budgets = [budget("user", 10, "*"), budget("user", 500, "A", outside=True)]
    backend.rules = [rule("user", 5, model="*"), rule("user", 50)]
    assert await held_to("A") == await counted_for("A") == [("user", "A", ())]


async def test_a_total_that_was_set_for_one_key_counts_everything(backend):
    backend.budgets = [budget("user", 10, "*"), budget("key", 20, "*", key_hash=KEY), ONLY_A_OUT]
    backend.rules = [rule("user", 5, model="*"), rule("key", 6, model="*", key_hash=KEY)]
    assert await held_to("A") == await counted_for("A") == [("key", "*", ())]
    assert await held_to("B") == await counted_for("B") == [("user", "*", ("A",)), ("key", "*", ())]


async def test_nothing_is_outside_the_totals_of_a_team(backend):
    backend.owners = {KEY: ["HONG", "team-x"]}
    scopes = ["team_user", "key", "team"]
    backend.budgets = [*(budget(s, 10, "*") for s in scopes), ONLY_A_OUT]
    backend.rules = [rule(s, 5, model="*") for s in scopes]
    assert await held_to("A") == await counted_for("A") == [(s, "*", ()) for s in scopes]


@pytest.mark.parametrize(
    ("budgets", "groups", "is_outside"),
    [
        ([budget("user", None, outside=True)], [], True),
        ([budget("user", None, outside=True), budget("group", 5, team_id="vip", outside=False)], ["vip"], False),
        ([budget("user", 5), budget("group", None, team_id="vip", outside=True)], ["dev", "vip"], True),
        ([budget("user", 5), budget("group", None, team_id="vip", outside=True)], ["dev"], False),
        ([budget("group", None, team_id="vip", outside=True), budget("user", 5, user_id="HONG")], ["vip"], False),
        ([budget("user", 5, outside=False), budget("user", 5, user_id="HONG", outside=True)], [], True),
        ([budget("user", 5, user_id="KIM", outside=True)], [], False),
        # Of several groups the backend says which budget comes first.
        ([budget("group", None, team_id="dev"), budget("group", 5, team_id="vip", outside=True)], ["dev", "vip"], True),
    ],
)
async def test_the_budget_that_applies_says_so(backend, budgets, groups, is_outside):
    """As the backend's tests of the same name."""
    with_groups(backend, *groups)
    backend.budgets, backend.budget_groups = [budget("user", 10, "*"), *budgets], {"A": ["vip", "dev"]}
    assert [b.model for b in await budgets_for("sk-hong", ["A"]) if b.model == "*"] == ([] if is_outside else ["*"])
    assert ("user", "*", ("A",) if is_outside else ()) in await held_to("B")


async def test_then_tpm_and_rpm_are_of_those_groups_too(backend):
    """As the backend's ``test_then_tpm_and_rpm_are_of_those_groups_too``."""
    with_groups(backend, "dev", "vip", "lab")
    backend.budgets = [
        budget("group", None, team_id="dev"),
        budget("group", 500, team_id="vip", outside=True),
        budget("group", 400, team_id="lab", outside=True),
    ]
    backend.budget_groups = {"A": ["vip", "lab", "dev"]}
    backend.rules = [rule("user", 1, 1), rule("group", team_id="dev")]
    backend.rules += [rule("group", 60, 100, team_id="vip"), rule("group", 50, 200, team_id="lab")]
    assert [(x.rpm, x.tpm) for x in await rules_for("sk-hong", "A")] == [(60, 200)], "and not without a limit"
    backend.rules = [rule("group", 60, 100, team_id="vip"), rule("user", 7, 7, user_id="HONG")]
    backend.now += 31
    assert [(x.rpm, x.tpm) for x in await rules_for("sk-hong", "A")] == [(7, 7)]


async def test_the_order_of_the_rules_does_not_change_the_name(backend):
    backend.names["models"] = ["A", "B", "C"]
    marks = [budget("user", None, model, outside=True) for model in "BA"]
    backend.budgets = [budget("user", 10, "*"), *marks]
    [there] = await budgets_for("sk-hong", ["C"])
    backend.budgets = [*reversed(marks), budget("user", 10, "*")]
    backend.now += 31
    await rules_for("sk-hong", "C")
    [and_back] = await budgets_for("sk-hong", ["C"])
    assert there == and_back and rate_limit.total_of(there) == f'spent:{MONTH}:user:HONG:*["A","B"]'


async def test_a_name_for_two_models_is_outside_when_both_are(backend):
    backend.names |= {"by_target": {"openai/x": ["A", "B"]}, "by_deployment_id": {"a1": "A"}}
    backend.budgets = [budget("user", 10, "*"), ONLY_A_OUT]
    assert await held_to("a1") == [] and await held_to("openai/x") == [("user", "*", ("A",))]
    backend.budgets.append(budget("user", None, "B", outside=True))
    backend.now += 31
    await rules_for("sk-hong", "A")
    assert await held_to("openai/x") == []


# ─── The money of calls under way ─────────────────────────────

DECEMBER = Window(MONTH, 0, FOREVER, "2027-01-01")


def total_of_hong(*without, nanos=10**6):
    return Budget("user", "HONG", "*", nanos, ("", "HONG", ""), DECEMBER, part_of("HONG"), without)


def calling(model, amount, times=1, is_called=True):
    return Call((model,), f"k:{model}", "HONG", times, is_called, amount, 0, (1e-9, 0.0), 1.0, 0.0)


@pytest.mark.parametrize(
    ("calls", "amount"),
    [
        ([calling("A", 500), calling("B", 30)], 30),
        ([calling("B", 30), calling("A", 500, is_called=False)], 30),
        ([calling("A", 500, times=2), calling("B", 30, is_called=False)], 60),
        ([calling("A", 500, times=2), calling("B", 30), calling("C", 40, is_called=False)], 120),
        ([calling("A", 500)], 0),
    ],
)
async def test_the_total_holds_the_money_of_the_others_only(redis, calls, amount):
    """Under the name it always has, so that nothing is lost in the moment a model is put outside."""
    one = total_of_hong("A")
    await redis.set(name(one.part, rate_limit.total_of(one)), 0)
    answer = await rate_limit.acquire({}, [one], calls)
    assert (answer.held.amounts if answer.held else {}) == ({"user:HONG:*": amount} if amount else {})


# ─── What counts in the total ─────────────────────────────────


def total(model, whose="user:HONG"):
    return name(part_of("HONG"), f"spent:{MONTH}:{whose}:{model}")


async def pay(nanos, model, owner=HONG):
    await spend.charge(KEY, owner, Cost(model, "", nanos, Tokens(1, 1, 0, 0)), time.time())


async def with_rules(backend, *budgets):
    """The gateway has read these budgets."""
    backend.budgets = list(budgets)
    backend.now += 31
    await rules_for("sk-hong", "A")


async def test_a_cost_outside_does_not_count_in_the_total(backend, redis):
    """The total of everything goes on beside it. It is what counts when the model comes back."""
    await with_rules(backend, budget("user", 10, "*"), budget("key", 10, "*"), ONLY_A_OUT)
    totals = [total(m, whose) for whose in ("user:HONG", f"key:{KEY}") for m in ("*", '*["A"]')]
    await redis.mset(dict.fromkeys(totals, 100))
    await pay(5, "A")
    await pay(7, "B")
    assert await redis.mget(totals) == ["112", "107"] * 2


async def test_no_total_starts_with_a_cost(backend, redis):
    await with_rules(backend, budget("user", 10, "*"), ONLY_A_OUT)
    await redis.set(total('*["A"]'), 0)
    await pay(7, "B")
    assert await redis.keys("*}spent:*") == [total('*["A"]')]


async def test_what_was_spent_moves_with_the_model(backend, redis):
    """$12 with $5 of them for A: $7 without A, and $12 again with it, at once and to the last cent."""
    of_hong = ("user", "", "HONG", "")

    async def counts():
        [one] = await budgets_for("sk-hong", ["B"])
        if isinstance(await rate_limit.acquire({}, [one]), rate_limit.Missing):
            await spend.load([one])
        return int(await redis.get(name(one.part, rate_limit.total_of(one))))

    await with_rules(backend, budget("user", 100, "*"))
    backend.totals = {(*of_hong, "*"): 10}
    assert await counts() == 10
    await pay(2, "B")
    backend.totals = {(*of_hong, "*"): 12, (*of_hong, '*["A"]'): 7}
    await with_rules(backend, budget("user", 100, "*"), ONLY_A_OUT)
    assert await counts() == 7
    await pay(3, "A")
    await pay(1, "B")
    assert await counts() == 8
    await with_rules(backend, budget("user", 100, "*"))
    assert await counts() == 16
    await pay(4, "B")
    await with_rules(backend, budget("user", 100, "*"), ONLY_A_OUT)
    assert await counts() == 8, "what was spent in between is with the portal"
    backend.totals = {(*of_hong, "*"): 20, (*of_hong, '*["A"]'): 12}
    await everywhere()
    assert await counts() == 12


async def everywhere():
    """Look at the totals of every shard."""
    await shards.run([])
    for _ in shards.layout():
        await spend.catch_up()


@pytest.fixture
def at_once(monkeypatch):
    monkeypatch.setattr(spend, "_STEP", 0)
    monkeypatch.setattr(spend, "_ROUND", 0)


async def test_a_backend_that_does_not_know_such_totals_starts_none(backend, redis, at_once):
    """It says 0, as if nothing had been spent. The total is asked for again, the next time by a newer one."""
    backend.knows_left_out = False
    backend.totals = {("user", "", "HONG", "", m): n for m, n in (("*", 12), ('*["A"]', 7))}
    await spend.load([total_of_hong("A"), total_of_hong()])
    assert await redis.mget(total("*"), total('*["A"]')) == ["12", None], "the others are started"
    backend.knows_left_out = True
    await spend.load([total_of_hong("A")])
    assert await redis.get(total('*["A"]')) == "7"
    backend.knows_left_out = False
    backend.totals = {("user", "", "HONG", "", "*"): 20}
    await everywhere()
    assert await redis.mget(total("*"), total('*["A"]')) == ["20", "7"]


async def test_the_portal_is_asked_for_such_a_total_by_its_name(backend, redis, at_once):
    names = ['*["glm-5"]', '*["a/b:c","{llama}:8b"]', '*["한글"]']
    backend.totals = {("user", "", "HONG", "", n): i + 1 for i, n in enumerate(names)}
    await redis.mset({total(n): 0 for n in names})
    await everywhere()
    assert await redis.mget(map(total, names)) == ["1", "2", "3"]
    one = total_of_hong("a/b:c", "{llama}:8b")
    assert name(one.part, rate_limit.total_of(one)) == total(names[1]), "and by the same one from the start"


# ─── Through the gateway ──────────────────────────────────────

ON_A, ON_B = 810_000_000, 1_620_000_000  # what USAGE costs there
OF_B = CHAT | {"model": "B"}


@pytest.fixture
def sold(upstreams):
    """A and B with prices. A is outside the total of $3."""
    backend = upstreams.backend
    backend.names = {"models": ["A", "B"], "by_deployment_id": {"a1": "A", "b1": "B"}, "by_target": {}}
    backend.prices = {"a1": [0.01, 0.1, 0.001, 0.02], "b1": [0.02, 0.2, 0.002, 0.04]}
    backend.rules, backend.budgets = [], [budget("user", 3 * DOLLAR, "*"), ONLY_A_OUT]

    def answer(request):
        model = json.loads(request.content)["model"]
        headers = {"x-litellm-model-group": model, "x-litellm-model-id": f"{model.lower()}1"}
        return httpx.Response(200, headers=headers, json={"choices": [], "usage": USAGE})

    upstreams.answer = answer
    return upstreams


async def codes(*bodies):
    return [(await call(body=body)).status_code for body in bodies]


async def test_who_used_up_the_total_goes_on_with_a_model_outside_it(sold, redis):
    assert await codes(OF_B, OF_B, OF_B) == [200, 200, 429]
    assert await codes(CHAT, CHAT, CHAT, CHAT, OF_B) == [200, 200, 200, 200, 429]
    refused = await call(body=OF_B)
    assert refused.json()["error"]["message"] == (
        "Budget reached for all models except A: $3.00 per month per user (personal keys). "
        "It starts again on 2027-01-01."
    )


async def test_a_model_outside_does_not_use_up_the_total(sold, redis):
    assert await codes(*[CHAT] * 5) == [200] * 5
    assert await codes(OF_B, OF_B, OF_B) == [200, 200, 429]
    assert await redis.mget(total("*"), total('*["A"]')) == [None, str(2 * ON_B)]


async def test_tpm_and_rpm_leave_it_out_too(sold, redis):
    sold.backend.budgets, sold.backend.rules = [ONLY_A_OUT], [rule("user", 2, model="*")]
    assert await codes(CHAT, CHAT, CHAT, OF_B, OF_B, OF_B, CHAT) == [200, 200, 200, 200, 200, 429, 200]
    refused = await call(body=OF_B)
    assert refused.json()["error"]["message"] == (
        "Rate limit reached for all models except A: 2 requests per minute per user (personal keys). "
        f"Try again in {refused.headers['retry-after']} seconds."
    )
    [counter] = await redis.keys("*}limit:*")
    assert await redis.hget(counter, "r") == "2"


async def test_tokens_outside_do_not_count(sold, redis):
    sold.backend.budgets, sold.backend.rules = [ONLY_A_OUT], [rule("user", tpm=60, model="*")]
    big = CHAT | {"max_tokens": 5000}
    assert await codes(OF_B, big, big, big) == [200, 200, 200, 200]
    [counter] = await redis.keys("*}limit:*")
    assert await redis.hget(counter, "t") == str(USAGE["total_tokens"])


@pytest.mark.parametrize(
    ("models", "says"),
    [(["glm-5", "a"], "a, glm-5"), (["c", "b", "a"], "a, b, c"), (list("abcde"), "5 of them")],
)
async def test_the_refusal_names_a_few_models_and_counts_many(sold, redis, models, says):
    outside = [budget("user", None, model, outside=True) for model in models]
    sold.backend.budgets = [budget("user", 0, "*"), *outside]
    message = (await call(body=OF_B)).json()["error"]["message"]
    assert message.startswith(f"Budget reached for all models except {says}: $0.00 per month")


async def test_calls_under_way_say_it_too(sold, redis):
    may_end, answer = asyncio.Event(), sold.answer
    sold.backend.budgets[0] = budget("user", DOLLAR, "*")

    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            await may_end.wait()
            yield json.dumps({"choices": [], "usage": USAGE}).encode()

    sold.answer = lambda request: httpx.Response(200, headers=answer(request).headers, stream=Slow())
    first = asyncio.create_task(call(body=OF_B))
    while not sold.sent:
        await asyncio.sleep(0.01)
    refused = await call(body=OF_B)
    assert refused.json()["error"]["message"].startswith("Budget almost reached for all models except A: calls in")
    may_end.set()
    assert (await first).status_code == 200


async def test_a_model_of_the_total_that_answers_instead_pays_into_it(sold, redis):
    """LiteLLM's own settings may hand a call over. The total cannot stop that, but it must see the money."""
    answer = sold.answer
    group = {"x-litellm-model-group": "B", "x-litellm-model-id": "b1"}
    sold.answer = lambda request: httpx.Response(200, headers=group, json={"choices": [], "usage": USAGE})
    assert await codes(OF_B, CHAT) == [200, 200]
    sold.answer = answer
    assert await codes(OF_B, CHAT) == [429, 200]


async def test_an_answer_that_nobody_signed_counts_in_the_total(sold, redis):
    """A call that may end at A or at B. Without a word of LiteLLM it is taken for B."""
    either = CHAT | {"fallbacks": ["B"]}
    sold.answer = lambda request: httpx.Response(200, json={"choices": [], "usage": USAGE})
    assert await codes(either, either, either, OF_B, CHAT) == [200, 200, 429, 429, 200]


async def test_a_call_that_may_end_at_both_needs_the_total(sold, redis):
    sold.backend.budgets[0] = budget("user", 0, "*")
    assert await codes(CHAT | {"fallbacks": ["B"]}, OF_B | {"fallbacks": ["A"]}, CHAT | {"model": "A,B"}) == [429] * 3
    assert await codes(CHAT, CHAT | {"model": "A,A"}, CHAT | {"fallbacks": ["A"]}) == [200] * 3


async def test_an_alias_is_outside_only_with_the_model_behind_it(sold, redis):
    """A name may stay marked when its model is gone and LiteLLM sends the calls on to another one."""
    sold.backend.names |= {"models": ["A", "B", "old"], "aliases": {"b1": ["old"]}}
    sold.backend.budgets.append(budget("user", None, "old", outside=True))
    of_old, headers = CHAT | {"model": "old"}, {"x-litellm-model-group": "old", "x-litellm-model-id": "b1"}
    sold.answer = lambda request: httpx.Response(200, headers=headers, json={"choices": [], "usage": USAGE})
    assert await codes(of_old, of_old, of_old, OF_B, CHAT) == [200, 200, 429, 429, 200]
    sold.backend.budgets.append(budget("user", None, "B", outside=True))
    sold.backend.rules = [rule("user", 0, model="*")]
    limit_rules.forget()
    assert await codes(of_old, OF_B, CHAT) == [200] * 3


async def test_a_name_that_litellm_does_not_list_is_never_outside(sold, redis):
    sold.backend.budgets.append(budget("user", None, "old", outside=True))
    sold.backend.budgets[0] = budget("user", 0, "*")
    assert await codes(CHAT | {"model": "old"}, CHAT) == [429, 200]
    sold.backend.names = None  # nobody could ask LiteLLM yet
    limit_rules.forget()
    assert await codes(CHAT | {"model": "old"}, CHAT) == [200, 200]


async def test_the_model_the_input_chooses_counts(sold, redis):
    sold.backend.input_rules = {
        "A": {"text": [[1000, "A"], [None, "B"]], "media": None},
        "B": {"text": [[1000, "B"], [None, "A"]], "media": None},
    }
    sold.backend.budgets[0] = budget("user", 0, "*")
    long = {"messages": [{"role": "user", "content": "a" * 8000}]}
    assert await codes(CHAT, CHAT | long, OF_B, OF_B | long) == [200, 429, 429, 200]


async def test_messages_leave_it_out_too(sold, redis):
    sold.backend.budgets[0] = budget("user", 0, "*")
    assert (await call("/v1/messages")).status_code == 200
    refused = await call("/v1/messages", OF_B)
    assert refused.json()["error"]["message"].startswith("Budget reached for all models except A: $0.00")


async def test_a_backend_that_does_not_know_such_totals_blocks_nobody(sold, redis):
    """While the backends are replaced. The next one that knows them says what was spent."""
    sold.backend.knows_left_out = False
    sold.backend.totals = {("user", "", "HONG", "", '*["A"]'): 3 * DOLLAR}
    assert await codes(OF_B) == [200]
    sold.backend.knows_left_out = True
    assert await codes(OF_B) == [429]


def test_nothing_outside_changes_no_name():
    one = total_of_hong()
    assert rate_limit.total_of(one) == f"spent:{MONTH}:user:HONG:*"
    assert holds.field_of(one) == holds.field_of(total_of_hong("A")) == "user:HONG:*"

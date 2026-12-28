"""What a call may cost before it has an answer, and what answers teach about that."""

import math

import pytest

from app import holds
from app.cost import Answerer, Tokens, cost_of
from app.holds import OTHERS, Lesson, calls_of, lesson_of
from app.limit_rules import Rules
from app.usage import Called, Expected

CHAT, KEY, WHO = "chat/completions", "k1", "HONG"
# Dollars per token of input, output, cache read and cache write.
DEAR, CHEAP = (4e-6, 20e-6, 0.4e-6, 5e-6), (2e-6, 30e-6, 0.2e-6, 2e-6)


@pytest.fixture(autouse=True)
def nothing_known():
    holds.forget()
    yield
    holds.forget()


def rules(prices=None, by_deployment_id=None, by_target=None):
    by_deployment_id = {"a1": "A", "a2": "A", "b1": "B"} if by_deployment_id is None else by_deployment_id
    prices = {"a1": DEAR, "a2": CHEAP, "b1": CHEAP} if prices is None else prices
    return Rules({}, {}, frozenset("AB"), by_deployment_id, by_target or {}, prices, {}, frozenset(), {}, {}, True, 0.0)


def calls(*names, of=None, called=None, text=1000, files=0, most=None, also=(), who=WHO):
    named = Called(list(names), len(names) if called is None else called, also)
    return calls_of(of or rules(), KEY, who, named, Expected(text, files, 0, most))


def answer(of, names, deployment, *tokens):
    return cost_of(of, CHAT, names, Answerer(deployment), Tokens(*tokens))


# ─── What a call may cost ─────────────────────────────────────


def test_a_call_is_taken_for_the_dearest_deployment_of_its_model():
    [call] = calls("A", most=300)
    assert (call.models, call.usual, call.times, call.is_called) == (("A",), "k1:A", 1, True)
    assert (call.input, call.most) == (1000, 300)
    assert call.price == (4e-6, 30e-6)


def test_files_count_roughly():
    assert calls("A", text=10, files=3)[0].input == 3010


def test_without_a_limit_of_its_own_the_output_has_none():
    assert calls("A")[0].most == -1


def test_a_model_named_twice_is_one_call_made_twice():
    first, second = calls("A", "B", "A")
    assert [(c.usual, c.times) for c in (first, second)] == [("k1:A", 2), ("k1:B", 1)]


def test_a_fallback_is_no_call_of_its_own():
    assert [(c.models, c.is_called) for c in calls("A", "B", called=1)] == [(("A",), True), (("B",), False)]


def test_every_call_may_end_at_the_same_fallback():
    """Each of them, but not one that is made there in the first place."""
    found = [(c.models, c.is_called, c.times) for c in calls("A", "A", "x", "B", called=3, also=("A",))]
    assert found[0] == (("A",), True, 2)
    assert (found[1][1:], found[2:]) == ((True, 1), [(("B",), False, 3), (("A",), False, 1)])
    assert [c.is_called for c in calls("A", "A", also=("A",))] == [True], "nothing else is called"


def test_other_names_for_a_model_share_what_is_known_of_it():
    assert [(c.models, c.usual) for c in calls("a1", "A")] == [(("A",), "k1:A"), (("A",), "k1:A")]


def test_a_name_for_two_models_may_cost_as_much_as_either():
    [call] = calls("vllm/x", of=rules(by_target={"vllm/x": ["B", "A"]}))
    assert (call.models, call.usual, call.price) == (("B", "A"), "k1:B", (4e-6, 30e-6))


@pytest.mark.parametrize("name", ["alias", "\ud800", "x" * 100_000])
def test_names_litellm_does_not_list_have_one_place_together(name):
    """Whatever a client sends must not become a name in Redis. An alias may stand for any model."""
    [call] = calls(name)
    assert (call.usual, call.price) == (f"k1:{OTHERS}", (4e-6, 30e-6))


@pytest.mark.parametrize("price", [0, -1e-6, math.nan, math.inf])
def test_a_price_that_is_none_holds_nothing(price):
    of = rules({"a1": (price,) * 4})
    [call] = calls("A", of=of)
    assert call.price == (0, 0)
    lesson = lesson_of([call], answer(rules({}), ["A"], "a1", 10, 20, 0, 0))
    assert (lesson.paid, lesson.guessed) == (0, 0)


# ─── What answers teach ───────────────────────────────────────


def taught(tokens, text=1000, deployment="a1", names=("A",), of=None, who=WHO):
    of = of or rules()
    return lesson_of(calls(*names, of=of, text=text, who=who), answer(of, list(names), deployment, *tokens))


def test_input_from_the_cache_makes_the_next_call_cheaper():
    lesson = taught((100, 50, 900, 0))
    assert (lesson.usual, lesson.guessed) == ("k1:A", 1000)
    assert lesson.paid == pytest.approx(100 + 900 / 10)


def test_so_does_a_cheaper_deployment():
    lesson = taught((1000, 60, 0, 0), deployment="a2")
    assert lesson.paid == pytest.approx(500), "half the price of the dearest input"
    # The other one has two thirds of the dearest output, and a new answer weighs one fifth.
    assert taught((1000, 60, 0, 0)).output == pytest.approx(40 / 5)


def test_an_answer_to_much_less_than_was_sent_says_nothing_about_the_input():
    """The guess is for the largest input of a request, and a fallback may have answered a small one."""
    lesson = taught((499, 60, 0, 0))
    assert (lesson.paid, lesson.guessed) == (0, 0)
    assert lesson.output > 0
    assert calls("A")[0].share == 1
    assert [taught(x).guessed for x in ((500, 60, 0, 0), (0, 60, 500, 0), (0, 60, 0, 500))] == [1000] * 3


def test_an_answer_of_another_named_model_teaches_about_that_one():
    assert taught((10, 5, 0, 0), deployment="b1", names=("A", "B")).usual == "k1:B"
    assert taught((10, 5, 0, 0), deployment="b1").usual == "k1:A", "nobody asked for B"


def test_nothing_is_learned_without_a_call():
    assert lesson_of([], answer(rules(), ["A"], "a1", 1, 1, 0, 0)) is None


def test_lessons_joined_give_what_they_give_one_after_the_other():
    one, two = Lesson("k1:A", 0.8, 100, 200, 60, 1000), Lesson("k1:A", 0.8, 50, 300, 10, 700)
    both = one.then(two)

    def after(known, *lessons):
        for x in lessons:
            paid, guessed, output = known or (0, 0, x.start)
            known = paid * x.keep + x.paid, guessed * x.keep + x.guessed, output * x.keep + x.output
        return known

    for known in (None, (7, 8, 9)):
        assert after(known, both) == pytest.approx(after(known, one, two))


# ─── What new keys start with ─────────────────────────────────


def test_a_new_key_starts_with_what_others_use_on_the_model():
    assert (calls("A")[0].share, calls("A")[0].start) == (1, 1000)
    for n in range(100):
        taught((2400, 300, 0, 0), who=f"U{n}")
    [call] = calls("A")
    assert call.share == pytest.approx(2.4, rel=0.05)
    # 300 tokens of a deployment with two thirds of the dearest price, and what is said of ten people before anybody is.
    assert call.start == pytest.approx((100 * 200 + 10 * 1000) / 110)
    assert (calls("B")[0].share, calls("B")[0].start) == (1, 1000)


def test_one_person_does_not_make_the_answers_of_a_model_short():
    """Or somebody could have many tiny ones first, and then as many long ones at once as they like."""
    for _ in range(500):
        taught((1000, 1, 0, 0))
    assert 900 < calls("A")[0].start < 1000


def test_long_answers_count_whoever_had_them():
    for _ in range(100):
        taught((1000, 9000, 0, 0))
    assert calls("A")[0].start == pytest.approx(6000, rel=0.02)


def test_the_people_of_a_model_are_the_last_hundred():
    for n in range(300):
        taught((1000, 9000 if n < 200 else 300, 0, 0), who=f"U{n}")
    assert len(holds._seen["A"].people) == 100
    assert holds._seen["A"].of_people == pytest.approx((100 * 200 + 10 * 1000) / 110)


def test_one_tiny_answer_does_not_say_what_large_ones_cost():
    taught((11, 10, 0, 0), text=1)
    assert calls("A")[0].share == pytest.approx(1.01, abs=0.01)


def test_no_share_is_taken_for_more_than_ten():
    for _ in range(50):
        taught((900_000, 10, 0, 0), text=1000)
    assert calls("A")[0].share == 10


def test_nonsense_from_a_model_server_stays_a_number():
    lesson = taught((10**9, 10**9, 10**9, 10**9))
    assert all(0 <= x < 10**12 for x in (lesson.paid, lesson.guessed, lesson.output))
    assert math.isfinite(calls("A")[0].start)

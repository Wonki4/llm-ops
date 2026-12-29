"""What an answer costs, and whose model pays for it."""

import json
from dataclasses import replace

import pytest

from app.cost import Answerer, Tokens, cost_of, tokens_of
from app.limit_rules import Rules
from app.usage import StreamUsage, usage_per_answer

CHAT, MESSAGES = "chat/completions", "messages"


def rules(prices, by_deployment_id, models=("A", "B")):
    return Rules({}, {}, frozenset(models), by_deployment_id, {}, prices, {}, frozenset(), {}, {}, True, 0.0)


def flat(price):
    return (price,) * 4


@pytest.mark.parametrize(
    ("path", "usage", "tokens"),
    [
        (
            CHAT,
            {"prompt_tokens": 1000, "completion_tokens": 100, "prompt_tokens_details": {"cached_tokens": 400}},
            (600, 100, 400, 0),
        ),
        (
            CHAT,
            {
                "prompt_tokens": 1000,
                "completion_tokens": 100,
                "cache_read_input_tokens": 400,
                "cache_creation_input_tokens": 50,
                "prompt_tokens_details": {"cached_tokens": 400, "cache_creation_tokens": 50},
            },
            (550, 100, 400, 50),
        ),
        (
            "responses",
            {"input_tokens": 1000, "output_tokens": 100, "input_tokens_details": {"cached_tokens": 400}},
            (600, 100, 400, 0),
        ),
        (
            MESSAGES,
            {
                "input_tokens": 600,
                "output_tokens": 100,
                "cache_read_input_tokens": 400,
                "cache_creation_input_tokens": 50,
            },
            (600, 100, 400, 50),
        ),
        ("embeddings", {"prompt_tokens": 7, "total_tokens": 7}, (7, 0, 0, 0)),
        ("embeddings", {"total_tokens": 7}, (7, 0, 0, 0)),
        (CHAT, {"prompt_tokens": 1, "completion_tokens": 2, "prompt_tokens_details": None}, (1, 2, 0, 0)),
        (CHAT, {"prompt_tokens": 5, "prompt_tokens_details": {"cached_tokens": 9}}, (0, 0, 9, 0)),
        (CHAT, {"prompt_tokens": -5, "completion_tokens": 10**30}, (0, 10**9, 0, 0)),
        (CHAT, {}, (0, 0, 0, 0)),
    ],
)
def test_the_four_kinds_of_tokens(path, usage, tokens):
    [counts] = usage_per_answer({"usage": usage})
    assert tokens_of(path, counts) == tokens
    stream = StreamUsage(path, strip=False)
    stream.feed(b"data: " + json.dumps({"choices": [], "usage": usage}).encode() + b"\n\n")
    assert tokens_of(path, stream.counts) == tokens


@pytest.mark.parametrize(
    ("path", "names", "deployment", "model", "nanos"),
    [
        (CHAT, ["A"], "a1", "A", 1_000_000),
        (CHAT, ["A", "B"], "b", "B", 9_000_000),  # the fallback answered and pays
        (MESSAGES, ["A", "B"], "a1", "A", 9_000_000),  # LiteLLM names the one that failed
        (MESSAGES, ["A"], "a1", "A", 1_000_000),
        (CHAT, ["A"], "", "A", 3_000_000),
        (CHAT, ["alias"], "a1", "alias", 1_000_000),
        (CHAT, ["alias"], "", "alias", 9_000_000),  # any model may stand behind it
        (CHAT, ["alias"], "added-just-now", "alias", 0),
        (CHAT, ["free"], "", "free", 0),
        (CHAT, ["free"], "f", "free", 0),
        (CHAT, ["a2"], "a2", "A", 3_000_000),  # called by the id of a deployment
        (CHAT, ["A"], "b", "A", 9_000_000),  # a fallback of LiteLLM's own settings
        (CHAT, ["A"], "added-just-now", "A", 3_000_000),
    ],
)
def test_who_pays_and_how_much(path, names, deployment, model, nanos):
    deployments = {"a1": "A", "a2": "A", "b": "B", "f": "free"}
    known = rules({"a1": flat(1e-6), "a2": flat(3e-6), "b": flat(9e-6)}, deployments, ("A", "B", "free"))
    cost = cost_of(known, path, names, Answerer(deployment), Tokens(1000, 0, 0, 0))
    assert (cost.model, cost.nanos) == (model, nanos)
    assert cost.deployment == ("" if path == MESSAGES and len(names) > 1 else deployment)


@pytest.mark.parametrize(
    ("path", "names", "by", "pays", "deployment", "nanos"),
    [
        # A Messages answer names the deployment that failed, also when LiteLLM's own settings went on to another model.
        (MESSAGES, ["A", "B"], ("a1", "B"), "B", "", 9_000_000),
        (MESSAGES, ["A"], ("a1", "B"), "B", "", 9_000_000),
        (MESSAGES, ["A", "B"], ("a1", "A"), "A", "a1", 1_000_000),
        (CHAT, ["A"], ("b", "B"), "B", "b", 9_000_000),
        (CHAT, ["A", "B"], ("b", "B"), "B", "b", 9_000_000),
        # LiteLLM says the name it was called by.
        (MESSAGES, ["alias"], ("a1", "alias"), "alias", "a1", 1_000_000),
        (CHAT, ["a2"], ("a2", "a2"), "A", "a2", 3_000_000),
        (CHAT, ["vllm/a"], ("a1", "vllm/a"), "A", "a1", 1_000_000),
        (CHAT, ["vllm/both"], ("b", "vllm/both"), "B", "b", 9_000_000),
        (CHAT, ["claude-router-41"], ("a1", "A"), "A", "a1", 1_000_000),
        # It went on to a name nobody else knows. That is not the model that failed.
        (CHAT, ["A"], ("b", "alias"), "alias", "b", 9_000_000),
        (MESSAGES, ["A"], ("a1", "alias"), "alias", "", 9_000_000),
        (CHAT, ["A"], ("added-just-now", "B"), "B", "added-just-now", 9_000_000),
    ],
)
def test_the_model_that_answered_pays(path, names, by, pays, deployment, nanos):
    deployments = {"a1": "A", "a2": "A", "b": "B"}
    known = rules({"a1": flat(1e-6), "a2": flat(3e-6), "b": flat(9e-6)}, deployments)
    known = replace(known, by_target={"vllm/a": ["A"], "vllm/both": ["A", "B"]})
    cost = cost_of(known, path, names, Answerer(*by), Tokens(1000, 0, 0, 0))
    assert (cost.model, cost.deployment, cost.nanos) == (pays, deployment, nanos)


def test_when_nobody_says_who_answered_a_model_within_the_total_pays():
    known = replace(rules({}, {"a1": "A", "b": "B"}), by_target={"vllm/both": ["A", "B"]})

    def payer(path, names, by=(), outside=("A",)):
        return cost_of(known, path, names, Answerer(*by), Tokens(1, 1, 0, 0), outside).model

    assert payer(MESSAGES, ["A", "B"], ("a1",)) == "B", "or a model within the total would answer beside it"
    assert payer(CHAT, ["vllm/both"]) == "B"
    assert payer(CHAT, ["A", "B"], ("a1",)) == "A", "here LiteLLM did say it"
    assert payer(CHAT, ["A"]) == "A"
    assert payer(CHAT, ["A", "B"], outside=("A", "B")) == "A"


def with_alias(prices=None):
    """``old`` is another name for B. LiteLLM lists it with B's deployment."""
    known = rules(prices or {"a1": flat(1e-6), "b": flat(9e-6)}, {"a1": "A", "b": "B"}, ("A", "B", "old"))
    return replace(known, aliases={"b": ["old"]})


@pytest.mark.parametrize(
    ("path", "names", "by", "pays", "deployment", "nanos"),
    [
        # The one that failed is named. What the other costs is known by its own deployments.
        (MESSAGES, ["A"], ("a1", "B"), "B", "", 9_000_000),
        (MESSAGES, ["A"], ("a1", "old"), "old", "", 9_000_000),
        (MESSAGES, ["A", "old"], ("a1", "old"), "old", "", 9_000_000),
        (MESSAGES, ["old"], ("b", "old"), "old", "b", 9_000_000),
        (CHAT, ["old"], ("b", "old"), "old", "b", 9_000_000),
        (CHAT, ["b"], ("b", "b"), "B", "b", 9_000_000),
        # A name that LiteLLM knows only from the key. It says the model's own, and nothing failed.
        (MESSAGES, ["mine"], ("a1", "A"), "A", "a1", 1_000_000),
    ],
)
def test_a_model_that_has_an_alias(path, names, by, pays, deployment, nanos):
    cost = cost_of(with_alias(), path, names, Answerer(*by), Tokens(1000, 0, 0, 0))
    assert (cost.model, cost.deployment, cost.nanos) == (pays, deployment, nanos)


def test_a_name_whose_deployments_nobody_knows_costs_what_the_dearest_does():
    """A backend from before gives those of a model with an alias to the alias alone."""
    known = rules({"a1": flat(1e-6), "b": flat(9e-6)}, {"a1": "A", "b": "old"}, ("A", "B", "old"))
    assert cost_of(known, MESSAGES, ["A"], Answerer("a1", "B"), Tokens(1000, 0, 0, 0)).nanos == 9_000_000
    free = rules({"b": flat(9e-6)}, {"a1": "A", "b": "B"})
    assert cost_of(free, MESSAGES, ["B"], Answerer("b", "A"), Tokens(1000, 0, 0, 0)).nanos == 0


def test_the_money_of_a_model_within_the_total_gets_there_under_every_name():
    def payer(path, names, by=(), outside=("old",), known=None):
        return cost_of(known or with_alias(), path, names, Answerer(*by), Tokens(1, 1, 0, 0), outside).model

    assert payer(CHAT, ["old"], ("b", "old")) == payer(MESSAGES, ["old"], ("b", "old")) == "B"
    assert payer(MESSAGES, ["A"], ("a1", "old")) == "B", "the deployment is the one that failed"
    assert payer(CHAT, ["old"]) == "B"
    assert payer(CHAT, ["old"], ("b", "old"), outside=("B", "old")) == "old"
    assert payer(CHAT, ["A"], ("b", ""), outside=("A",)) == "B", "it says who answered, though not by its name"
    # LiteLLM does not list every alias.
    unlisted = rules({}, {"a1": "A", "b": "B"})
    assert payer(CHAT, ["old"], ("b", "old"), known=unlisted) == "B"
    assert payer(MESSAGES, ["A"], ("a1", "old"), known=unlisted) == "A", "nobody knows, so the one asked for"
    assert payer(CHAT, ["old"], ("b", "old"), outside=("B", "old"), known=unlisted) == "old"


def test_without_a_known_deployment_each_price_is_the_highest():
    known = rules({"a1": (1e-6, 9e-6, 0, 0), "a2": (3e-6, 2e-6, 1e-7, 0)}, {"a1": "A", "a2": "A"})
    assert cost_of(known, CHAT, ["A"], Answerer(), Tokens(10, 10, 10, 10)).nanos == 30_000 + 90_000 + 1_000


def test_the_four_prices():
    known = rules({"a1": (1e-6, 2e-6, 3e-6, 4e-6)}, {"a1": "A"})
    cost = cost_of(known, CHAT, ["A"], Answerer("a1"), Tokens(1, 10, 100, 1000))
    assert cost.nanos == 1_000 + 20_000 + 300_000 + 4_000_000


def test_a_price_below_a_nano_dollar_is_not_lost():
    known = rules({"a1": (0, 0, 2.8e-9, 0)}, {"a1": "A"})
    assert cost_of(known, CHAT, ["A"], Answerer("a1"), Tokens(0, 0, 1000, 0)).nanos == 2800
    known = rules({"a1": (0, 0, 2.8e-10, 0)}, {"a1": "A"})
    assert cost_of(known, CHAT, ["A"], Answerer("a1"), Tokens(0, 0, 10, 0)).nanos == 3


def test_a_model_without_a_price_is_recorded_with_its_tokens():
    cost = cost_of(rules({}, {}), CHAT, ["A"], Answerer(), Tokens(5, 6, 7, 8))
    assert (cost.model, cost.deployment, cost.nanos, cost.tokens) == ("A", "", 0, (5, 6, 7, 8))

"""What an answer costs, and whose model pays for it."""

import json

import pytest

from app.cost import Tokens, cost_of, tokens_of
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
    cost = cost_of(known, path, names, deployment, Tokens(1000, 0, 0, 0))
    assert (cost.model, cost.nanos) == (model, nanos)
    assert cost.deployment == ("" if path == MESSAGES and len(names) > 1 else deployment)


def test_without_a_known_deployment_each_price_is_the_highest():
    known = rules({"a1": (1e-6, 9e-6, 0, 0), "a2": (3e-6, 2e-6, 1e-7, 0)}, {"a1": "A", "a2": "A"})
    assert cost_of(known, CHAT, ["A"], "", Tokens(10, 10, 10, 10)).nanos == 30_000 + 90_000 + 1_000


def test_the_four_prices():
    known = rules({"a1": (1e-6, 2e-6, 3e-6, 4e-6)}, {"a1": "A"})
    assert cost_of(known, CHAT, ["A"], "a1", Tokens(1, 10, 100, 1000)).nanos == 1_000 + 20_000 + 300_000 + 4_000_000


def test_a_price_below_a_nano_dollar_is_not_lost():
    known = rules({"a1": (0, 0, 2.8e-9, 0)}, {"a1": "A"})
    assert cost_of(known, CHAT, ["A"], "a1", Tokens(0, 0, 1000, 0)).nanos == 2800
    known = rules({"a1": (0, 0, 2.8e-10, 0)}, {"a1": "A"})
    assert cost_of(known, CHAT, ["A"], "a1", Tokens(0, 0, 10, 0)).nanos == 3


def test_a_model_without_a_price_is_recorded_with_its_tokens():
    cost = cost_of(rules({}, {}), CHAT, ["A"], "", Tokens(5, 6, 7, 8))
    assert (cost.model, cost.deployment, cost.nanos, cost.tokens) == ("A", "", 0, (5, 6, 7, 8))

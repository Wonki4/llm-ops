"""What an answer costs, and which model pays for it.

Every answer costs money once. Four kinds of tokens have their own price, that of the
deployment that answered. LiteLLM names it and its model in headers.
"""

from collections.abc import Collection, Container, Mapping, Sequence
from dataclasses import dataclass
from typing import NamedTuple

from app.limit_rules import Rules

_NANO = 10**9
_FREE = (0.0, 0.0, 0.0, 0.0)

# More than any answer holds. A model server that reports nonsense must not break the sums.
MOST_TOKENS = 10**9


class Tokens(NamedTuple):
    input: int  # neither read from a cache nor written to one
    output: int
    cache_read: int
    cache_write: int


class Answerer(NamedTuple):
    """Who answered, by the headers of LiteLLM. Empty is what it does not say."""

    deployment: str = ""
    group: str = ""  # the model, by the name LiteLLM called it


@dataclass(frozen=True)
class Cost:
    model: str
    deployment: str  # empty when nobody knows which one answered
    nanos: int  # nano-dollars
    tokens: Tokens
    price: tuple[float, ...] = _FREE  # dollars per token of each kind


def tokens_of(path: str, usage: Mapping[str, int]) -> Tokens:
    """The four kinds of tokens in what an answer says it used."""

    def most(*names: str) -> int:
        return min(MOST_TOKENS, max(0, *(usage.get(name, 0) for name in names)))

    output = most("completion_tokens", "output_tokens")
    read = most("cache_read_input_tokens", "cached_tokens")
    write = most("cache_creation_input_tokens", "cache_creation_tokens")
    given = most("prompt_tokens", "input_tokens")
    if not (given or output):
        given = most("total_tokens")
    # Anthropic counts cached input apart from the input, everyone else inside it.
    return Tokens(given if path == "messages" else max(0, given - read - write), output, read, write)


def dearest(rules: Rules, models: Collection[str]) -> tuple[float, ...]:
    """The highest price of each kind that an answer of these models may have.

    A name without a known deployment may be an alias, which may stand for any model.
    """
    if rules.deployments.keys().isdisjoint(models):
        models = rules.models
    possible = [rates for model in models if (rates := rules.dearest.get(model))]
    return tuple(map(max, zip(*possible, strict=True))) if possible else _FREE


def cost_of(
    rules: Rules, path: str, names: Sequence[str], by: Answerer, tokens: Tokens, outside: Container[str] = ()
) -> Cost:
    """The money of one answer. ``names`` are the models of the request, the one to answer first.

    The model that answered pays, also when LiteLLM's own settings made another one do it. When several may have
    answered and nobody says which, one pays that is not ``outside`` the total of the person: that total must
    never miss money. So the model behind an alias pays when only the alias is outside.
    """
    asked = [rules.meant_by(name) for name in names]
    if by.group:
        possible = rules.meant_by(by.group)
        is_its_own = any(by.deployment in rules.deployments.get(model, ()) for model in possible)
        went_on = not is_its_own and set(possible).isdisjoint(asked[0])
    else:
        possible = list(dict.fromkeys(model for models in asked for model in models))
        went_on = len(set(names)) > 1  # maybe
    # After a fallback the header of a Messages answer names the deployment that failed.
    deployment = "" if path == "messages" and went_on else by.deployment
    model = answered = rules.by_deployment_id.get(deployment)
    if answered not in possible:
        behind = [rules.by_deployment_id[d] for m in possible for d in rules.deployments.get(m, ())]
        likely = [*possible, *([answered] if answered else behind or [m for models in asked for m in models])]
        model = next((m for m in likely if m not in outside), possible[0])
    if (price := rules.prices.get(deployment)) is None:
        # Any deployment of these models may have answered. Rather too much than too little.
        is_served = not rules.models.isdisjoint(possible)
        price = dearest(rules, possible) if not deployment or is_served else _FREE
    dollars = sum(count * rate for count, rate in zip(tokens, price, strict=True))
    return Cost(model, deployment, round(dollars * _NANO), tokens, price)

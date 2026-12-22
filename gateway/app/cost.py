"""What an answer costs, and which model pays for it.

Every answer costs money once. Four kinds of tokens have their own price, that of the
deployment that answered, which LiteLLM names in a header.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import NamedTuple

from app.limit_rules import Rules

_NANO = 10**9

# More than any answer holds. A model server that reports nonsense must not break the sums.
_MOST_TOKENS = 10**9


class Tokens(NamedTuple):
    input: int  # neither read from a cache nor written to one
    output: int
    cache_read: int
    cache_write: int


@dataclass(frozen=True)
class Cost:
    model: str
    deployment: str  # empty when nobody knows which one answered
    nanos: int  # nano-dollars
    tokens: Tokens


def tokens_of(path: str, usage: Mapping[str, int]) -> Tokens:
    """The four kinds of tokens in what an answer says it used."""

    def most(*names: str) -> int:
        return min(_MOST_TOKENS, max(0, *(usage.get(name, 0) for name in names)))

    output = most("completion_tokens", "output_tokens")
    read = most("cache_read_input_tokens", "cached_tokens")
    write = most("cache_creation_input_tokens", "cache_creation_tokens")
    given = most("prompt_tokens", "input_tokens")
    if not (given or output):
        given = most("total_tokens")
    # Anthropic counts cached input apart from the input, everyone else inside it.
    return Tokens(given if path == "messages" else max(0, given - read - write), output, read, write)


def cost_of(rules: Rules, path: str, names: Sequence[str], deployment: str, tokens: Tokens) -> Cost:
    """The money of one answer. ``names`` are the models of the request, the one to answer first.

    ``deployment`` is what LiteLLM's header says. After a fallback the header of a Messages answer
    names the deployment that failed, so it counts there only when the request names a single model.
    """
    if path == "messages" and len(set(names)) > 1:
        deployment = ""
    meant = [rules.meant_by(name) for name in names]
    answered = rules.by_deployment_id.get(deployment)
    model = answered if any(answered in models for models in meant) else meant[0][0]
    if (price := rules.prices.get(deployment)) is None:
        # Any of the named models' deployments may have answered. Rather too much than too little.
        named = {m for models in meant for m in models}
        if not deployment and not named & rules.models:
            named = rules.models  # an alias, which may stand for any of them
        possible = [p for d, m in rules.by_deployment_id.items() if m in named and (p := rules.prices.get(d))]
        price = [max(rates) for rates in zip(*possible, strict=True)] if possible else (0, 0, 0, 0)
    dollars = sum(count * rate for count, rate in zip(tokens, price, strict=True))
    return Cost(model, deployment, round(dollars * _NANO), tokens)

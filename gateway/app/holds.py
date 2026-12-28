"""What a call may cost, held against its budgets while it runs.

What an answer costs is known when it ends. Until then the budgets have to see the calls under way, or
as many as arrive at once go over a budget together. How long an answer gets and how much of the input
comes from a cache cannot be known before, but the answers a key has had on a model tell a lot. So each
key remembers in Redis, by model, what it paid for its input against what the gateway had guessed, and
how long its answers are. ``app.rate_limit`` works out the money from that and holds it, and
``app.spend`` lets go of it in the same step in which it adds the real cost.

A key without a past starts with what this gateway has seen of the model, whoever called it. The past of a key
only makes its answers longer than that, never shorter: anybody can have a few tiny ones before many long ones.
"""

from collections import Counter, OrderedDict, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from math import inf
from typing import NamedTuple

from app.cost import Cost, dearest
from app.limit_rules import Budget, Rules
from app.usage import Called, Expected

OTHERS = "?"  # stands for every model LiteLLM does not list. What clients write must not become names in Redis

MOST_SHARE = 10  # the input is held for ten times the guess at most
WEIGHT = 1000  # tokens a first guess counts for. "hi" is guessed as 1 token and has 11, which says nothing of others
KEEP = 0.8  # of what was known, with each new answer
_KEEP_OF_ALL = 0.999  # of what is known of a model, where many answers come together
_OUTPUT = 1000  # tokens, before anything is known
_PEOPLE = 100  # the last ones a model had answers for
_NOBODY = 10  # people who count as having had _OUTPUT tokens, so that one alone does not say how long answers are
_MOST = 10**12  # tokens. More than any answer, and small enough to stay a whole number in Redis

SLOT = 600  # seconds. Held money is let go after one to two of them when nobody does it, as after a crash
_DAY = 86400


class Call(NamedTuple):
    """A model a request names, and what is needed to say what that may cost.

    One that is called and may be called instead of another as well is there twice.
    """

    models: tuple[str, ...]  # which it may be
    usual: str  # where Redis has what is usual for the key
    who: str
    times: int  # at most
    is_called: bool  # and not instead of another one
    input: int  # tokens, as guessed
    most: int  # the output it allows in tokens, -1 when it does not say
    price: tuple[float, float]  # dollars per token of input and output, of the dearest deployment
    share: float  # what a new key pays for its input against the guess
    start: float  # and how long its answers are at least, in tokens


@dataclass(frozen=True)
class Held:
    """The money that is held for a request, in nano-dollars."""

    slot: int  # when
    amounts: dict[str, int]  # by ``field_of``


class Lesson(NamedTuple):
    """What an answer changes about what is usual for a key: ``known * keep`` and these, for each of the three."""

    usual: str
    keep: float
    paid: float  # what the input cost, in tokens at the full price of the dearest deployment
    guessed: float  # tokens of input
    output: float
    start: float  # the output to begin with

    def then(self, later: "Lesson") -> "Lesson":
        """Both in one."""
        keep = later.keep
        return self._replace(
            keep=self.keep * keep,
            paid=self.paid * keep + later.paid,
            guessed=self.guessed * keep + later.guessed,
            output=self.output * keep + later.output,
        )


class _Seen:
    """The answers of a model to everybody, the last thousand above all."""

    __slots__ = ("paid", "guessed", "output", "answers", "people", "together")

    def __init__(self):
        self.paid = self.guessed = self.output = self.answers = self.together = 0.0
        self.people: OrderedDict[str, float] = OrderedDict()  # how long the answers of each are

    @property
    def share(self) -> float:
        return min((self.paid + WEIGHT) / (self.guessed + WEIGHT), MOST_SHARE)

    @property
    def start(self) -> float:
        return max((self.output + _OUTPUT) / (self.answers + 1), self.of_people)

    @property
    def of_people(self) -> float:
        """The same with one voice for each person, however many answers they had."""
        return (self.together + _NOBODY * _OUTPUT) / (len(self.people) + _NOBODY)

    def add(self, who: str, paid: float, guessed: float, output: float) -> None:
        self.paid = self.paid * _KEEP_OF_ALL + paid
        self.guessed = self.guessed * _KEEP_OF_ALL + guessed
        self.output = self.output * _KEEP_OF_ALL + output
        self.answers = self.answers * _KEEP_OF_ALL + 1
        before = self.people.pop(who, None)
        now = output if before is None else before * KEEP + output * (1 - KEEP)
        self.people[who] = now
        self.together += now - (before or 0)
        if len(self.people) > _PEOPLE:
            self.together -= self.people.popitem(last=False)[1]


_seen: defaultdict[str, _Seen] = defaultdict(_Seen)  # by model


def calls_of(rules: Rules, key_hash: str, who: str, called: Called, likely: Expected) -> list[Call]:
    """Every model a request names, with how often it is called at most."""
    found = []
    made = Counter(called.models[: called.calls])
    # All calls may end at the same model, those that are made there in the first place aside.
    instead = {name: called.calls - made[name] for name in (*called.models[called.calls :], *called.also)}
    named = [(name, times, True) for name, times in made.items()]
    named += [(name, times, False) for name, times in instead.items() if times]
    for name, times, is_called in named:
        models = tuple(rules.meant_by(name))
        place = models[0] if models[0] in rules.models else OTHERS
        seen = _seen[place]
        rates = dearest(rules, models)
        found.append(
            Call(
                models=models,
                usual=f"{key_hash}:{place}",
                who=who,
                times=times,
                is_called=is_called,
                input=likely.input,
                most=-1 if likely.most is None else likely.most,
                price=(rates[0], rates[1]),
                share=seen.share,
                start=seen.start,
            )
        )
    return found


def lesson_of(calls: Sequence[Call], cost: Cost) -> Lesson | None:
    """What the answer to one of these calls teaches. It is to be asked only when that said what it used."""
    call = next((c for c in calls if cost.model in c.models), calls[0] if calls else None)
    if call is None:
        return None
    full_input, full_output = call.price
    tokens, rates = cost.tokens, cost.price
    paid = guessed = 0.0
    # An answer that read much less than was guessed is to another input: the guess is for the largest one.
    read = tokens.input + tokens.cache_read + tokens.cache_write
    if full_input and read * 2 >= call.input:
        money = tokens.input * rates[0] + tokens.cache_read * rates[2] + tokens.cache_write * rates[3]
        paid, guessed = _within(money / full_input), _within(call.input)
    output = _within(tokens.output * rates[1] / full_output if full_output else tokens.output)
    _seen[call.usual.partition(":")[2]].add(call.who, paid, guessed, output)
    return Lesson(call.usual, KEEP, paid, guessed, output * (1 - KEEP), call.start)


def _within(tokens: float) -> float:
    return min(tokens, _MOST) if 0 < tokens < inf else 0.0


# ─── Names in Redis ───────────────────────────────────────────


def field_of(budget: Budget) -> str:
    """Whose held money it is. Without the period: what runs over midnight is held against the new one as well."""
    return f"{budget.scope}:{budget.subject}:{budget.model}"


def held_key(slot: int | str) -> str:
    return f"held:{slot}"


def usual_keys(now: float) -> tuple[str, str]:
    """Where today's numbers are, and yesterday's."""
    day = int(now // _DAY)
    return f"usual:{day}", f"usual:{day - 1}"


def forget() -> None:
    """Start over, as in a new process."""
    _seen.clear()
